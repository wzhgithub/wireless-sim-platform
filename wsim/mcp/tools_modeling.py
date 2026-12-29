"""The modeling tools of the MCP server: a measured walk attached to a venue, the snapshots of a
``Twin`` session, its ``Live Site`` put back, an appearance model stored, a vocabulary kept, and
the satellite and electronic-warfare figures of the engine's pure modules.

Seven tools, each a thin adapter over what the platform already does. ``attach_measured_walk``
closes the loop between a walk test and a calibration: it maps a CSV as ``map_walk_csv`` does,
stores the measured walk as a document of the store, and names it among the ``precomputed_fields``
of a new version of a ``Twin Venue`` — which is the only place ``calibrate_field`` reads a walk
from. ``manage_snapshot``, ``restore_site`` and ``manage_terminology`` are the gateway's own: who
the caller is comes from the context, and what another ``User`` owns, what belongs to a
``Live Site`` and what was never stored are refused by the gateway, exactly as they are over HTTP.
Such a refusal — a 404 that reveals nothing, a 403 that changes nothing — travels to the caller
as it was raised. ``upload_gltf`` carries an appearance model as Base64 text and never as a path.
``steer_satellite_beam`` and ``ew_terrain_compute`` only compute: they read nothing of the
gateway and no file of the host, and the same arguments make the same answer.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused
with ``SCHEMA_VALIDATION_ERROR`` (400) before anything is read, mapped or computed, and the
refusal names the argument. An argument sent as ``null`` counts as one that was not sent, and an
argument no tool reads is passed over. A ``bool`` is never read as a number or a count, a number
that is not finite is outside every range, and no integer is beyond what 64 bits hold.

An object or an array argument is read throughout before it is used, without recursing. Refused
in it, wherever it lies: a string that cannot be written as UTF-8, which a document can carry as
an escape and neither an answer nor the store can hold; an integer beyond what 64 bits hold; a
number that is not finite; a key that is not text; and an object or an array that holds itself,
which a caller in the process of the server can send and a walk that recursed would follow
forever.

A refusal the platform itself raises — of a CSV by the mapper that reads it, of a model by the
store that keeps it — is passed on as it is: its ``details`` name a ``reason``. A refusal by a
pure module of the engine, which raises plain errors, is answered as a 400 that names the
argument the module names.

Nothing is kept between calls: the module holds its functions and read-only tables alone, every
input schema is made for the server that registers the tools, and a tool works only from the
context and the arguments of its own call.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import math
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Literal, cast

import numpy as np
from pydantic import BaseModel, ValidationError

from wsim.adapters.csv_walk_mapper import MAX_CSV_BYTES, map_walk_csv
from wsim.contracts import (
    PrecomputedFieldRef,
    SchemaValidationError,
    TerminologyProfile,
    TwinSnapshotCreateRequest,
    TwinVenue,
    TwinVenueSummary,
    canonical_json_bytes,
)
from wsim.engine_ref.beams import ground_tracking_gain_db, steer_uv_toward
from wsim.engine_ref.isl_routing import IslEdge, isl_routing_table, solve_isl_route
from wsim.engine_ref.military_ew import (
    dsss_processing_gain_db,
    fhss_channel_hz,
    fhss_collision_probability,
    follower_jammer_band,
    lpi_detection_probability,
    reactive_jammer_active,
    sweep_jammer_band,
)
from wsim.engine_ref.ntn_rain import doppler_precompensate, rain_attenuation_db
from wsim.engine_ref.orbits import SatelliteState
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS
from wsim.engine_ref.terrain_dem import DemGrid, sample_elevation_m, terrain_los_loss
from wsim.mcp import McpContext, McpServer, ToolSpec
from wsim.twin.coverage import measured_points_of

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.gateway.service import GatewayService

__all__ = [
    "MAX_DEM_SIDE",
    "MAX_ISL_DESTINATIONS",
    "MAX_ISL_EDGES",
    "MAX_ISL_NODES",
    "MAX_TERRAIN_SAMPLES",
    "register_modeling_tools",
]

#: The largest whole number a signed 64-bit integer holds: no integer inside an argument is
#: beyond it, since the store keeps its own in one and a message cannot write a larger out.
_MAX_INT64 = (1 << 63) - 1

#: How large a table of heights the terrain action reads, on either side; and how many places it
#: reads along a path. A larger grid or a longer reading would take the server's memory and time
#: for one call.
MAX_DEM_SIDE = 256
MAX_TERRAIN_SAMPLES = 4096
#: How large a snapshot of inter-satellite links the route action reads. By the least delay the
#: table runs one search from each satellite, so both counts bound what one call may cost.
MAX_ISL_EDGES = 2048
MAX_ISL_NODES = 256
MAX_ISL_DESTINATIONS = 64
#: The most one appearance model may hold once its Base64 text is decoded, and the longest text
#: any model of that size can be written in: four characters for every three bytes.
_MAX_GLTF_BYTES = 8 * 1024 * 1024
_MAX_GLTF_TEXT = 4 * ((_MAX_GLTF_BYTES + 2) // 3)

#: Bounds of the figures the two tools that compute read: generous past anything radio is asked
#: for, and narrow enough that no allowed argument overflows what a float holds.
_MAX_FREQUENCY_HZ = 1e14
_MAX_POSITION_M = 1e10
_MAX_HEIGHT_KM = 100.0
_MAX_HEIGHT_M = 1e7
_MAX_GAIN_DB = 300.0
_MAX_SNR_DB = 300.0
_MAX_TIME_S = 1e9
_LOWEST_ELEVATION_DEG = 1e-6
_LOWEST_EARTH_FACTOR = 1e-3
_MAX_DELAY_S = 3600.0
_MAX_CAPACITY_MBPS = 1e12
_MAX_ID_LENGTH = 128
#: How deeply one argument may nest objects and arrays.
_MAX_DEPTH = 32

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")

#: The action each tool with one takes.
_SNAPSHOT_ACTIONS: tuple[str, ...] = ("list", "save", "get", "delete")
_GLTF_ACTIONS: tuple[str, ...] = ("upload", "meta")
_TERMINOLOGY_ACTIONS: tuple[str, ...] = ("list", "save", "get")
_BEAM_ACTIONS: tuple[str, ...] = (
    "steer_uv",
    "tracking_gain",
    "rain_attenuation",
    "doppler_precomp",
    "isl_route",
)
_EW_ACTIONS: tuple[str, ...] = (
    "sweep_band",
    "reactive_active",
    "follower_band",
    "fhss_channel",
    "fhss_collision",
    "dsss_gain",
    "lpi_detection",
    "terrain_los",
)
_ISL_OBJECTIVES: tuple[str, ...] = ("min_delay", "min_hops")

#: What an option of a tool is where a caller names none: what the mapper takes itself.
_DEFAULT_STREAM_ID = "csv-walk"
_DEFAULT_OBJECT_ID = "probe-1"
_DEFAULT_WALK_HEIGHT_M = 1.5
_DEFAULT_TIME_ORIGIN = "1970-01-01T00:00:00Z"

#: MCP's own hint that a tool changes nothing, for the tools that only compute: a client may
#: then call them without asking its user each time.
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


def _shown(bound: float | int | None) -> str:
    """A bound as a message writes it: a whole number in all of its digits, and another number
    shortly."""
    return f"{bound:g}" if isinstance(bound, float) else str(bound)


def _bounds(
    low: float | None,
    high: float | None,
    *,
    low_open: bool = False,
    high_open: bool = False,
) -> str:
    """``"greater than 0 and less than 90"``, ``"at least 1"``, ``"at most 20"``."""
    lower = (
        None if low is None else ("greater than" if low_open else "at least") + f" {_shown(low)}"
    )
    upper = None if high is None else ("less than" if high_open else "at most") + f" {_shown(high)}"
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
    """Read an object or an array argument throughout and refuse what no answer can hold.

    Refused wherever it lies: a string that cannot be written as UTF-8; an integer beyond what
    64 bits hold; a number that is not finite; a value JSON has no kind for, as a set or bytes;
    a key that is not text; an object or an array nested more than :data:`_MAX_DEPTH` levels deep;
    and one that holds itself, directly or through what it holds. The walk keeps a stack of its
    own and recurses not at all, so a structure of any depth is read without exhausting the
    interpreter, and one that holds itself is refused where a walk that recursed would never end.
    """
    # Each entry is a value to read, or a container leaving the walk. A container that leaves is
    # the entry's own reference, so it stays alive and its identity is not reused while it is an
    # ancestor of what is being read.
    pending: list[tuple[Any, bool, int]] = [(value, False, 0)]
    ancestors: set[int] = set()
    while pending:
        item, leaving, depth = pending.pop()
        if leaving:
            ancestors.discard(id(item))
        elif isinstance(item, str):
            _text_value(argument, item)
        elif isinstance(item, bool):
            continue
        elif isinstance(item, int):
            if abs(item) > _MAX_INT64:
                raise _refusal(
                    argument,
                    f"holds an integer of {item.bit_length()} bits, and none inside it is beyond"
                    " what 64 bits hold",
                    reason="out_of_range",
                    minimum=-_MAX_INT64,
                    maximum=_MAX_INT64,
                )
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise _refusal(argument, "holds a number that is not finite", reason="not_finite")
        elif isinstance(item, (dict, list, tuple)):
            if id(item) in ancestors:
                raise _refusal(
                    argument,
                    "holds itself, directly or through what it holds",
                    reason="cyclic_argument",
                )
            if depth >= _MAX_DEPTH:
                raise _refusal(
                    argument,
                    f"is nested more than {_MAX_DEPTH} objects and arrays deep",
                    reason="too_deep",
                    limit=_MAX_DEPTH,
                )
            if isinstance(item, dict) and not all(isinstance(key, str) for key in item):
                raise _refusal(argument, "holds a key that is not a string", reason="wrong_type")
            ancestors.add(id(item))
            pending.append((item, True, depth))
            children = (*item.keys(), *item.values()) if isinstance(item, dict) else tuple(item)
            pending.extend((child, False, depth + 1) for child in children)
        elif item is not None:
            raise _refusal(
                argument,
                f"holds a value JSON has no kind for: {_kind(item)}",
                reason="wrong_type",
            )


def _saying(name: str, text: str) -> str:
    """Text that says something: not empty and not only spaces."""
    if not text.strip():
        raise _refusal(name, "must be a non-empty string", reason="empty")
    return text


def _text(args: dict[str, Any], name: str, *, default: str | None = None) -> str:
    """A text argument that says something: ``default`` when it is left out or is ``null``, and
    required where no default is given."""
    value = _sent(args, name)
    if value is None:
        if default is None:
            raise _refusal(name, "is required", reason="missing_argument")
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
    default: float | None = None,
    low: float | None = None,
    high: float | None = None,
    low_open: bool = False,
    high_open: bool = False,
) -> float:
    """The number argument ``name``, finite and inside its bounds where it has any; ``default``
    when it is left out or is ``null``, and required where no default is given."""
    value = _sent(args, name)
    if value is None:
        if default is None:
            raise _refusal(name, "is required", reason="missing_argument")
        return default
    number = _number_value(name, value)
    below = low is not None and (number <= low if low_open else number < low)
    above = high is not None and (number >= high if high_open else number > high)
    if below or above:
        raise _refusal(
            name,
            f"must be {_bounds(low, high, low_open=low_open, high_open=high_open)}, not {number:g}",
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


def _integer(
    args: dict[str, Any],
    name: str,
    *,
    default: int | None = None,
    at_least: int | None = None,
    at_most: int | None = None,
) -> int:
    """The integer argument ``name`` inside its bounds; ``default`` when it is left out or is
    ``null``, and required where no default is given."""
    value = _sent(args, name)
    if value is None:
        if default is None:
            raise _refusal(name, "is required", reason="missing_argument")
        return default
    whole = _integer_value(name, value)
    if (at_least is not None and whole < at_least) or (at_most is not None and whole > at_most):
        raise _refusal(
            name,
            f"must be {_bounds(at_least, at_most)}, not {_written(whole)}",
            reason="out_of_range",
            minimum=at_least,
            maximum=at_most,
        )
    return whole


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


def _one_of(
    args: dict[str, Any], name: str, allowed: Sequence[str], *, default: str | None = None
) -> str:
    """An argument that must be one of ``allowed``: ``default`` when it is left out or is
    ``null``, and required where no default is given."""
    value = _sent(args, name)
    if value is None:
        if default is None:
            raise _refusal(name, "is required", reason="missing_argument")
        return default
    return _one_of_value(name, value, allowed)


def _object(args: dict[str, Any], name: str) -> dict[str, Any] | None:
    """An object argument read throughout by :func:`_utf8_tree`: ``None`` when it is left out or
    is ``null``."""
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


def _names(args: dict[str, Any], name: str) -> list[str] | None:
    """An argument that is an array of text, each saying something and none longer than an id:
    ``None`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, list):
        raise _wrong_type(name, value, "an array of strings")
    if not value:
        raise _refusal(name, "must hold at least one string", reason="empty")
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise _refusal(
                name,
                f"must hold non-empty strings only, and entry {index} is not one",
                reason="wrong_type" if not isinstance(item, str) else "empty",
                index=index,
            )
        if len(item) > _MAX_ID_LENGTH:
            raise _refusal(
                name,
                f"must hold strings of at most {_MAX_ID_LENGTH} characters, and entry {index} is"
                " longer",
                reason="out_of_range",
                limit=_MAX_ID_LENGTH,
                index=index,
            )
        try:
            item.encode("utf-8")
        except UnicodeEncodeError:
            raise _refusal(
                name,
                f"holds a string that is not UTF-8 text at entry {index}",
                reason="not_utf8",
                index=index,
            ) from None
    return list(value)


def _read_as[Model: BaseModel](args: dict[str, Any], name: str, model: type[Model]) -> Model:
    """The object argument ``name``, read as the contract ``model``.

    What the contract refuses is refused as a schema error that names the argument and lists each
    field that is wrong and why; what was sent is not echoed back.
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


def _vector(
    args: dict[str, Any], name: str, *, at_most: float, length: int = 3
) -> tuple[float, ...]:
    """A required argument that is an array of ``length`` finite numbers, none of them beyond
    ``at_most`` in size."""
    value = _sent(args, name)
    if value is None:
        raise _refusal(name, "is required", reason="missing_argument")
    if not isinstance(value, (list, tuple)):
        raise _wrong_type(name, value, f"an array of {length} numbers")
    if len(value) != length:
        raise _refusal(
            name,
            f"must hold {length} numbers, not {len(value)}",
            reason="malformed",
            expected_length=length,
        )
    numbers: list[float] = []
    for index, item in enumerate(value):
        number = _number_value(name, item)
        if abs(number) > at_most:
            raise _refusal(
                name,
                f"must hold numbers of at most {_shown(at_most)} in size, and number {index + 1}"
                " of it is not",
                reason="out_of_range",
                minimum=-at_most,
                maximum=at_most,
                index=index,
            )
        numbers.append(number)
    return tuple(numbers)


def _pair(args: dict[str, Any], name: str, *, default: tuple[float, float]) -> tuple[float, float]:
    """An argument that is an array of two finite numbers: ``default`` when it is left out or is
    ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, list):
        raise _wrong_type(name, value, "an array of two numbers")
    if len(value) != 2:
        raise _refusal(
            name,
            f"must hold 2 numbers, not {len(value)}",
            reason="malformed",
            expected_length=2,
        )
    first = _number_value(name, value[0])
    second = _number_value(name, value[1])
    return first, second


def _content(args: dict[str, Any], name: str, *, limit: int, reason: str) -> str:
    """The text the caller sent: required, and of at most ``limit`` bytes of UTF-8.

    The size is measured in bytes, and never counted in characters: a character of UTF-8 takes
    from one byte to four. A text with more characters than the limit is too large without being
    measured; one with fewer is measured, and may still be too large.
    """
    text = _text(args, name)
    if len(text) > limit or len(text.encode("utf-8")) > limit:
        raise _refusal(name, f"must be at most {limit} bytes of UTF-8", reason=reason, limit=limit)
    return text


def _by_engine[T](fallback: str, names: Sequence[str], call: Callable[[], T]) -> T:
    """What ``call``, a function of the engine's pure modules, gives.

    Such a module refuses an argument it cannot read by raising a plain ``ValueError``. Here that
    is answered as a 400 which names the argument the module names, where its message names one
    of ``names`` — in the order given, so that the argument most likely at fault is named — and
    ``fallback`` otherwise. Every other error of the kind a caller's argument can cause is
    answered the same way, so that none of them reaches the caller raw.
    """
    try:
        return call()
    except (ValueError, TypeError, OverflowError, IndexError, ZeroDivisionError) as refused:
        message = str(refused)
        named = next((name for name in names if name in message), fallback)
        raise _refusal(
            named, f"is refused by the engine: {message}", reason="invalid_argument"
        ) from None


def _not_computable(figure: str) -> SchemaValidationError:
    return SchemaValidationError(
        "these arguments give a figure that is not a finite number, so no JSON answer can carry"
        f" it: {figure}",
        details={"reason": "not_computable", "figure": figure},
    )


def _answered(value: Any) -> None:
    """Refuse a figure of ``value``, wherever it lies among the fields of a result, that is not a
    finite number: JSON carries neither an infinity nor a number that is not a number."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _not_computable(repr(value))
    elif dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            _answered(getattr(value, field.name))
    elif isinstance(value, dict):
        for item in (*value.keys(), *value.values()):
            _answered(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _answered(item)


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _csv(args: dict[str, Any]) -> str:
    """The CSV of a walk, sent as ``csv_text`` or as ``raw_csv`` and never as both."""
    if _sent(args, "csv_text") is not None and _sent(args, "raw_csv") is not None:
        raise _refusal(
            "raw_csv",
            "was sent beside csv_text: send the CSV under one of its two names",
            reason="ambiguous_argument",
        )
    text, raw = _sent(args, "csv_text"), _sent(args, "raw_csv")
    return _content(
        {"csv_text": text if text is not None else raw},
        "csv_text",
        limit=MAX_CSV_BYTES,
        reason="csv_too_large",
    )


def _sha256(args: dict[str, Any]) -> str:
    """The digest a stored model is named by: 64 hexadecimal digits, in lower case as the store
    writes it. It is matched before the gateway is asked, so that nothing but a digest is ever
    looked up."""
    digest = _text(args, "sha256")
    if _SHA256.fullmatch(digest) is None:
        raise _refusal("sha256", "must be 64 hexadecimal digits", reason="out_of_range", length=64)
    return digest.lower()


def _filename(args: dict[str, Any]) -> str:
    """The name of an appearance model: a plain file name that ends in ``.glb`` or ``.gltf``.

    The name says which of the two forms of glTF the bytes are in, and nothing else: the store
    keeps a model under the digest of its bytes. A name that names a folder, that climbs out of
    one with ``..``, or that holds a control character is refused all the same, so that no path
    of the host is ever pieced together from what a caller sends.
    """
    name = _text(args, "filename")
    if (
        len(name) > 255
        or name != name.strip()
        or ".." in name
        or "/" in name
        or "\\" in name
        or any(ord(character) < 32 or ord(character) == 127 for character in name)
    ):
        raise _refusal(
            "filename",
            "must be a plain file name: no folder, no '..', no leading or trailing space and no"
            " control character",
            reason="unsafe_filename",
        )
    if not name.lower().endswith((".glb", ".gltf")):
        raise _refusal(
            "filename",
            "must end in .glb or .gltf, which say which of the two forms of glTF the bytes are in",
            reason="unsupported_filename",
        )
    return name


def _heights(args: dict[str, Any]) -> list[list[float]]:
    """``elevations_m`` as a table of finite heights: an array of rows, each with as many heights
    as the first, of at most :data:`MAX_DEM_SIDE` on either side."""
    value = _sent(args, "elevations_m")
    if value is None:
        raise _refusal("elevations_m", "is required", reason="missing_argument")
    if not isinstance(value, list):
        raise _wrong_type("elevations_m", value, "a table of heights: an array of rows")
    if not value:
        raise _refusal("elevations_m", "must hold at least one row", reason="malformed")
    if len(value) > MAX_DEM_SIDE:
        raise _refusal(
            "elevations_m",
            f"must hold at most {MAX_DEM_SIDE} rows, not {len(value)}",
            reason="too_large",
            limit=MAX_DEM_SIDE,
        )
    columns = len(value[0]) if isinstance(value[0], list) else 0
    if not columns:
        raise _refusal("elevations_m", "must hold rows of at least one height", reason="malformed")
    if columns > MAX_DEM_SIDE:
        raise _refusal(
            "elevations_m",
            f"must hold rows of at most {MAX_DEM_SIDE} heights, not {columns}",
            reason="too_large",
            limit=MAX_DEM_SIDE,
        )
    table: list[list[float]] = []
    for index, row in enumerate(value):
        if not isinstance(row, list) or len(row) != columns:
            held = len(row) if isinstance(row, list) else _kind(row)
            raise _refusal(
                "elevations_m",
                f"must be a table: row {index} holds {held} and the first row holds {columns}"
                " heights",
                reason="malformed",
                row=index,
            )
        heights: list[float] = []
        for column, cell in enumerate(row):
            height = _number_value("elevations_m", cell)
            if abs(height) > _MAX_HEIGHT_M:
                raise _refusal(
                    "elevations_m",
                    f"must hold heights of at most {_shown(_MAX_HEIGHT_M)} metres in size, and the"
                    f" one at row {index} and column {column} is not",
                    reason="out_of_range",
                    maximum=_MAX_HEIGHT_M,
                    minimum=-_MAX_HEIGHT_M,
                    row=index,
                    column=column,
                )
            heights.append(height)
        table.append(heights)
    return table


def _link_text(link: dict[str, Any], field: str, index: int) -> str:
    """One id of the link at ``index`` of ``edges``: text that says something."""
    value = link.get(field)
    if value is None:
        raise _refusal(
            "edges",
            f"has no {field} at link {index}",
            reason="missing_argument",
            index=index,
            field=field,
        )
    if not isinstance(value, str) or not value.strip():
        raise _refusal(
            "edges",
            f"must hold links whose {field} is a non-empty string, and link {index} is not",
            reason="wrong_type" if not isinstance(value, str) else "empty",
            index=index,
            field=field,
        )
    if len(value) > _MAX_ID_LENGTH:
        raise _refusal(
            "edges",
            f"must hold links whose {field} is at most {_MAX_ID_LENGTH} characters, and link"
            f" {index} is longer",
            reason="out_of_range",
            limit=_MAX_ID_LENGTH,
            index=index,
            field=field,
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(
            "edges",
            f"holds a link whose {field} is not UTF-8 text, at link {index}",
            reason="not_utf8",
            index=index,
            field=field,
        ) from None
    return value


def _link_number(link: dict[str, Any], field: str, index: int, *, at_most: float) -> float:
    """One number of the link at ``index`` of ``edges``: required, finite and from 0 to
    ``at_most``."""
    value = link.get(field)
    if value is None:
        raise _refusal(
            "edges",
            f"has no {field} at link {index}",
            reason="missing_argument",
            index=index,
            field=field,
        )
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refusal(
            "edges",
            f"must hold links whose {field} is a number, and at link {index} it is {_kind(value)}",
            reason="wrong_type",
            index=index,
            field=field,
        )
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number) or number < 0.0 or number > at_most:
        raise _refusal(
            "edges",
            f"must hold links whose {field} is from 0 to at most {_shown(at_most)}, and at link"
            f" {index} it is not",
            reason="out_of_range",
            index=index,
            field=field,
            minimum=0.0,
            maximum=at_most,
        )
    return number


def _edges(args: dict[str, Any]) -> list[IslEdge]:
    """``edges`` as the links of a snapshot: at most :data:`MAX_ISL_EDGES` of them, joining at most
    :data:`MAX_ISL_NODES` satellites. Each link is read field by field, and a refusal says which
    link and which field is at fault."""
    value = _sent(args, "edges")
    if value is None:
        raise _refusal("edges", "is required", reason="missing_argument")
    if not isinstance(value, list):
        raise _wrong_type("edges", value, "an array of links")
    if len(value) > MAX_ISL_EDGES:
        raise _refusal(
            "edges",
            f"must hold at most {MAX_ISL_EDGES} links, not {len(value)}",
            reason="too_large",
            limit=MAX_ISL_EDGES,
        )
    edges: list[IslEdge] = []
    satellites: set[str] = set()
    for index, link in enumerate(value):
        if not isinstance(link, dict):
            raise _refusal(
                "edges",
                f"must hold objects, and link {index} is {_kind(link)}",
                reason="wrong_type",
                index=index,
            )
        source = _link_text(link, "src_id", index)
        destination = _link_text(link, "dst_id", index)
        delay_s = _link_number(link, "delay_s", index, at_most=_MAX_DELAY_S)
        capacity_mbps = _link_number(link, "capacity_mbps", index, at_most=_MAX_CAPACITY_MBPS)
        link_up = link.get("link_up")
        if link_up is None:
            link_up = True
        if not isinstance(link_up, bool):
            raise _refusal(
                "edges",
                f"must hold links whose link_up is a boolean, and at link {index} it is"
                f" {_kind(link_up)}",
                reason="wrong_type",
                index=index,
                field="link_up",
            )
        edges.append(IslEdge(source, destination, delay_s, capacity_mbps, link_up))
        satellites.update((source, destination))
    if len(satellites) > MAX_ISL_NODES:
        raise _refusal(
            "edges",
            f"must join at most {MAX_ISL_NODES} satellites, not {len(satellites)}",
            reason="too_large",
            limit=MAX_ISL_NODES,
        )
    return edges


# ---------------------------------------------------------------------------
# What the tools are adapters of: the gateway's own use cases
# ---------------------------------------------------------------------------


def _attach_measured_walk(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """Attach the readings of a CSV to a new version of a stored venue, as a measured walk it
    ships. The walk is stored before the venue, since the venue names it; a venue that is then
    refused leaves the walk's document in the store under its digest, where nothing names it."""
    stream_id = _text(args, "stream_id", default=_DEFAULT_STREAM_ID)
    mapped = map_walk_csv(
        _csv(args),
        stream_id=stream_id,
        column_map=_names_of(args, "column_map"),
        node_id_map=_names_of(args, "node_id_map"),
        origin_lon_lat=_lon_lat(args, "origin_lon_lat"),
        default_object_id=_text(args, "default_object_id", default=_DEFAULT_OBJECT_ID),
        default_dst_node_id=_text_or_none(args, "default_dst_node_id"),
        default_height_m=_number(args, "default_height_m", default=_DEFAULT_WALK_HEIGHT_M),
        time_origin_iso=_text(args, "time_origin_iso", default=_DEFAULT_TIME_ORIGIN),
        source_note=_any_text(args, "source_note", default=""),
    )
    # A calibration fits what a walk measured against a field by the reference-signal power of
    # each reading. A walk with none of them has nothing to fit, and a version is never replaced,
    # so such a walk is not attached at all.
    points = measured_points_of(mapped.measured_walk)
    if not points:
        raise _refusal(
            "csv_text",
            "holds no reading of a reference-signal power (rsrp_dbm), so there is nothing for"
            " calibrate_field to fit it to",
            reason="no_reading_to_fit",
        )
    venue_id = _text(args, "venue_id")
    version = _text(args, "version")
    new_version = _text(args, "new_version")
    if new_version == version:
        raise _refusal(
            "new_version",
            "must name a version other than the one the walk is attached to: a version already"
            " stored is never replaced",
            reason="same_version",
        )
    field_id = _text(args, "field_id", default=stream_id)
    name = _any_text(args, "name", default="")
    gateway = _service(ctx).twin
    venue = gateway.get_venue(ctx.actor, venue_id, version).venue
    # The new version is written out to be stored, and its summary to be answered. A venue that
    # holds a string neither can carry is refused here, before anything is stored.
    _utf8_tree("venue_id", venue.model_dump(mode="json"))
    shipped = [field.field_id for field in venue.precomputed_fields]
    if field_id in shipped:
        raise _refusal(
            "field_id",
            "is the id of a field this venue already ships, and two fields of one venue never"
            f" share an id: name the walk otherwise. The venue ships {', '.join(shipped)}",
            reason="duplicate_field_id",
        )

    # Imported here, and not at the top of the module, as the gateway and the store import it: the
    # built-in venues are an examples package.
    from presets_examples.venues.lab_studio import FIELD_CATEGORY, FIELD_SUFFIX

    # The walk's document is written once, under the digest of its bytes, as every venue's own
    # fields are; the same CSV with the same options names the same document.
    uri, digest = _service(ctx).store.put_bytes(
        FIELD_CATEGORY, canonical_json_bytes(mapped.measured_walk), FIELD_SUFFIX
    )
    # Nobody computed a measured walk, so its ``method`` says so: that is what tells a calibration
    # its readings were recorded and not made as reference data.
    reference = PrecomputedFieldRef(
        field_id=field_id,
        name=name,
        kind="measured_walk",
        uri=uri,
        artifact_sha256=digest,
        source_note=mapped.data_origin.note,
    )
    # The new version is read again as a Twin Venue, so that everything the contract holds a
    # venue to — its field ids among them — is checked on what will be stored.
    kept = [field.model_dump(mode="json") for field in venue.precomputed_fields]
    try:
        attached = TwinVenue.model_validate(
            {
                **venue.model_dump(mode="json"),
                "version": new_version,
                "precomputed_fields": [*kept, reference.model_dump(mode="json")],
            }
        )
    except ValidationError as error:
        raise _refusal(
            "new_version",
            f"does not make a Twin Venue that can be stored: {error.error_count()} field(s) are"
            " wrong",
            reason="malformed",
        ) from None
    saved = gateway.save_venue(ctx.actor, attached)
    return {
        "venue": TwinVenueSummary(
            venue_id=attached.venue_id,
            version=attached.version,
            name=attached.name,
            kind=attached.kind,
            sha256=saved.sha256,
            owner_user_id=saved.owner_user_id,
            created_at=saved.created_at,
        ).model_dump(mode="json"),
        "field": reference.model_dump(mode="json"),
        "field_id": field_id,
        "asset_version": attached.version,
        "point_count": len(points),
        "row_count": mapped.row_count,
        "binding_map": mapped.binding_map.model_dump(mode="json"),
        "source_sha256": mapped.source_sha256,
        "detected_columns": dict(mapped.detected_columns),
    }


def _manage_snapshot(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The snapshots of a session the caller may see, saved, read and deleted by the gateway.

    Each action reads all of its arguments before the gateway is asked anything, so that a call
    that makes no sense is refused without the gateway.
    """
    action = _one_of(args, "action", _SNAPSHOT_ACTIONS)
    if action == "list":
        session_id = _text(args, "session_id")
        listing = _service(ctx).twin.list_snapshots(ctx.actor, session_id)
        return listing.model_dump(mode="json")
    if action == "save":
        request = TwinSnapshotCreateRequest(
            session_id=_text(args, "session_id"),
            name=_text(args, "name"),
            run_id=_text_or_none(args, "run_id"),
            sim_time_s=_number(args, "sim_time_s", default=0.0, low=0.0),
            state=_object(args, "state") or {},
        )
        return _service(ctx).twin.save_snapshot(ctx.actor, request).model_dump(mode="json")
    if action == "get":
        snapshot_id = _text(args, "snapshot_id")
        found = _service(ctx).twin.get_snapshot(ctx.actor, snapshot_id)
        return found.model_dump(mode="json")
    snapshot_id = _text(args, "snapshot_id")
    _service(ctx).twin.delete_snapshot(ctx.actor, snapshot_id)
    return {"snapshot_id": snapshot_id, "deleted": True}


def _restore_site(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The ``Live Site`` of a session's scene put back as the gateway puts it."""
    session_id = _text(args, "session_id")
    restored = _service(ctx).twin.restore_site(ctx.actor, session_id)
    return restored.model_dump(mode="json")


def _decoded(args: dict[str, Any]) -> bytes:
    """The bytes of the Base64 text the caller sent as ``data_base64``: at most
    :data:`_MAX_GLTF_BYTES` of them, read from the standard alphabet only.

    The text is measured before it is decoded, so that a larger one is refused without being
    read; and what is decoded is written again, since a Base64 text that decodes to bytes it is
    not the writing of is not the text of any encoder.
    """
    text = _text(args, "data_base64")
    if len(text) > _MAX_GLTF_TEXT:
        raise _refusal(
            "data_base64",
            "must hold at most "
            f"{_MAX_GLTF_BYTES} bytes once decoded, and its text is longer than any such model is"
            " written in",
            reason="too_large",
            limit=_MAX_GLTF_BYTES,
        )
    try:
        encoded = text.encode("ascii")
        data = base64.b64decode(encoded, validate=True)
    except (UnicodeEncodeError, binascii.Error):
        raise _refusal(
            "data_base64",
            "must be Base64 text: the standard alphabet, padded, with nothing else in it",
            reason="not_base64",
        ) from None
    if base64.b64encode(data) != encoded:
        raise _refusal(
            "data_base64",
            "must be Base64 text as the bytes it holds are written in it, not another reading"
            " of them",
            reason="not_base64",
        )
    if len(data) > _MAX_GLTF_BYTES:
        raise _refusal(
            "data_base64",
            f"must hold at most {_MAX_GLTF_BYTES} bytes once decoded, not {len(data)}",
            reason="too_large",
            limit=_MAX_GLTF_BYTES,
        )
    return data


def _upload_gltf(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """An appearance model stored from the Base64 text the caller sent, or the size of one stored
    under a digest. No path is read: the model is the text itself."""
    action = _one_of(args, "action", _GLTF_ACTIONS)
    if action == "meta":
        digest = _sha256(args)
        # The bytes are read to be measured and are not sent back: a model may be megabytes.
        return {"sha256": digest, "size_bytes": len(_service(ctx).twin.get_gltf(digest))}
    filename = _filename(args)
    data = _decoded(args)
    return _service(ctx).twin.put_gltf(data, filename)


def _manage_terminology(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The vocabularies the caller may see, one saved and one read, by the gateway. Each action
    reads its arguments before the gateway is asked anything."""
    action = _one_of(args, "action", _TERMINOLOGY_ACTIONS)
    if action == "list":
        profiles = _service(ctx).twin.list_terminology(ctx.actor)
        return {"profiles": [profile.model_dump(mode="json") for profile in profiles]}
    if action == "save":
        profile = _read_as(args, "profile", TerminologyProfile)
        return _service(ctx).twin.save_terminology(ctx.actor, profile).model_dump(mode="json")
    profile_id = _text(args, "profile_id")
    version = _text(args, "version")
    found = _service(ctx).twin.get_terminology(ctx.actor, profile_id, version)
    return found.model_dump(mode="json")


# ---------------------------------------------------------------------------
# steer_satellite_beam: the satellite figures, as the engine's pure modules give them
# ---------------------------------------------------------------------------


def _dot(first: Sequence[float], second: Sequence[float]) -> float:
    return math.fsum(left * right for left, right in zip(first, second, strict=True))


def _size(vector: Sequence[float]) -> float:
    return math.hypot(*vector)


def _steer_uv(args: dict[str, Any]) -> dict[str, Any]:
    """The ``(u, v)`` of a satellite's UV plane that a beam points at to reach a target."""
    position = _vector(args, "satellite_position_m", at_most=_MAX_POSITION_M)
    velocity = _vector(args, "satellite_velocity_mps", at_most=SPEED_OF_LIGHT_MPS)
    target = _vector(args, "target_position_m", at_most=_MAX_POSITION_M)
    greatest = _number(args, "max_off_nadir_deg", default=60.0, low=0.0, high=90.0, high_open=True)
    distance = _size(position)
    if distance <= 0.0:
        raise _refusal(
            "satellite_position_m",
            "must stand away from the centre of the Earth",
            reason="out_of_range",
        )
    zenith = [component / distance for component in position]
    along = _dot(velocity, zenith)
    if (
        _size([component - along * axis for component, axis in zip(velocity, zenith, strict=True)])
        <= 0.0
    ):
        raise _refusal(
            "satellite_velocity_mps",
            "must move the satellite across the sky: a velocity along the line to the centre of"
            " the Earth gives its UV plane no direction",
            reason="invalid_argument",
        )
    offset = [place - satellite for place, satellite in zip(target, position, strict=True)]
    if _size(offset) <= 0.0:
        raise _refusal(
            "target_position_m",
            "must stand apart from the satellite",
            reason="out_of_range",
        )
    if _dot(offset, zenith) >= 0.0:
        raise _refusal(
            "target_position_m",
            "must stand towards the nadir from the satellite, not at or above the plane of its"
            " horizon",
            reason="out_of_range",
        )
    state = SatelliteState(
        position_m=np.asarray(position, dtype=np.float64),
        velocity_mps=np.asarray(velocity, dtype=np.float64),
    )
    u, v = _by_engine(
        "target_position_m",
        ("max_off_nadir_deg", "target_position_m", "satellite_position_m"),
        lambda: steer_uv_toward(state, target, max_off_nadir_deg=greatest),
    )
    _answered((u, v))
    return {
        "u": u,
        "v": v,
        "off_nadir_deg": math.degrees(math.asin(min(1.0, math.hypot(u, v)))),
    }


def _tracking_gain(args: dict[str, Any]) -> dict[str, Any]:
    """The gain of a dish on the ground that follows a satellite, or that it is not followed."""
    ground = _vector(args, "ground_position_m", at_most=_MAX_POSITION_M)
    satellite = _vector(args, "satellite_position_m", at_most=_MAX_POSITION_M)
    gain = _number(args, "max_gain_db", low=-_MAX_GAIN_DB, high=_MAX_GAIN_DB)
    beamwidth = _number(
        args, "half_power_beamwidth_deg", low=0.0, low_open=True, high=180.0, high_open=True
    )
    error = _number(args, "pointing_error_deg", default=0.0, low=0.0, high=180.0)
    horizon = _number(args, "min_elevation_deg", default=0.0, low=-90.0, high=90.0)
    if _size(ground) <= 0.0:
        raise _refusal(
            "ground_position_m",
            "must stand away from the centre of the Earth",
            reason="invalid_argument",
        )
    if ground == satellite:
        raise _refusal(
            "satellite_position_m",
            "must stand apart from ground_position_m",
            reason="invalid_argument",
        )
    read = _by_engine(
        "satellite_position_m",
        ("pointing_error_deg", "min_elevation_deg", "max_gain_db", "half_power_beamwidth_deg"),
        lambda: ground_tracking_gain_db(
            ground,
            satellite,
            max_gain_db=gain,
            half_power_beamwidth_deg=beamwidth,
            pointing_error_deg=error,
            min_elevation_deg=horizon,
        ),
    )
    # A satellite below the least elevation is not followed: the engine gives no gain for it.
    followed = math.isfinite(read)
    return {"visible": followed, "gain_db": read if followed else None}


def _rain_attenuation(args: dict[str, Any]) -> dict[str, Any]:
    """The rain on a slant path: how hard it attenuates, over what length, and what that comes
    to."""
    frequency = _number(args, "freq_ghz", low=0.1, high=100.0)
    rate = _number(args, "rain_rate_mm_h", low=0.0, high=500.0)
    elevation = _number(args, "elevation_deg", low=_LOWEST_ELEVATION_DEG, high=90.0)
    rain_height = _number(args, "rain_height_km", default=3.0, low=0.0, high=_MAX_HEIGHT_KM)
    station_height = _number(args, "station_height_km", default=0.0, low=0.0, high=_MAX_HEIGHT_KM)
    tilt = _number(args, "polarization_tilt_deg", default=45.0, low=-90.0, high=90.0)
    read = _by_engine(
        "elevation_deg",
        ("freq_ghz", "rain_rate_mm_h", "elevation_deg", "rain_height_km", "station_height_km"),
        lambda: rain_attenuation_db(
            frequency,
            rate,
            elevation,
            rain_height_km=rain_height,
            station_height_km=station_height,
            polarization_tilt_deg=tilt,
        ),
    )
    _answered(read)
    return {
        "specific_attenuation_db_per_km": read.specific_attenuation_db_per_km,
        "effective_path_km": read.effective_path_km,
        "attenuation_db": read.attenuation_db,
    }


def _doppler_precomp(args: dict[str, Any]) -> dict[str, Any]:
    """A transmitter's carrier moved against the shift its link is expected to cause.

    The velocity and the error of its estimate are read strictly inside the speed of light, at
    either sign. At that speed the carrier would be moved by the whole of itself: to no carrier
    at all for a link closing at it, and to twice the nominal for one receding.
    """
    carrier = _number(args, "carrier_freq_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    velocity = _number(
        args,
        "radial_velocity_mps",
        low=-SPEED_OF_LIGHT_MPS,
        high=SPEED_OF_LIGHT_MPS,
        low_open=True,
        high_open=True,
    )
    error = _number(
        args,
        "velocity_estimate_error_mps",
        default=0.0,
        low=-SPEED_OF_LIGHT_MPS,
        high=SPEED_OF_LIGHT_MPS,
        low_open=True,
        high_open=True,
    )
    read = _by_engine(
        "carrier_freq_hz",
        ("carrier_freq_hz", "radial_velocity_mps", "velocity_estimate_error_mps"),
        lambda: doppler_precompensate(carrier, velocity, velocity_estimate_error_mps=error),
    )
    _answered(read)
    return {
        "nominal_freq_hz": read.nominal_freq_hz,
        "predicted_shift_hz": read.predicted_shift_hz,
        "compensated_tx_freq_hz": read.compensated_tx_freq_hz,
        "residual_error_hz": read.residual_error_hz,
    }


def _isl_route(args: dict[str, Any]) -> dict[str, Any]:
    """One route over a snapshot of links, or the next hop of every satellite towards each of a
    set of destinations: the first where ``src_id`` and ``dst_id`` are sent, the second where
    ``destinations`` is, and never both or neither."""
    edges = _edges(args)
    objective = cast(
        "Literal['min_delay', 'min_hops']",
        _one_of(args, "objective", _ISL_OBJECTIVES, default="min_delay"),
    )
    floor = _number(args, "min_capacity_mbps", default=0.0, low=0.0, high=_MAX_CAPACITY_MBPS)
    destinations = _names(args, "destinations")
    source = _text_or_none(args, "src_id")
    target = _text_or_none(args, "dst_id")
    if destinations is not None:
        beside = [
            name for name, sent in (("src_id", source), ("dst_id", target)) if sent is not None
        ]
        if beside:
            raise _refusal(
                "destinations",
                f"was sent beside {' and '.join(beside)}: send destinations alone for the routing"
                " table, or src_id and dst_id alone for one route",
                reason="ambiguous_argument",
            )
        if len(destinations) > MAX_ISL_DESTINATIONS:
            raise _refusal(
                "destinations",
                f"must name at most {MAX_ISL_DESTINATIONS} destinations, not {len(destinations)}",
                reason="too_large",
                limit=MAX_ISL_DESTINATIONS,
            )
        table = _by_engine(
            "destinations",
            ("min_capacity_mbps",),
            lambda: isl_routing_table(
                edges, destinations, objective=objective, min_capacity_mbps=floor
            ),
        )
        entries = sorted(
            (source_id, target_id, hop) for (source_id, target_id), hop in table.items()
        )
        return {
            "table": [
                {"src_id": source_id, "dst_id": target_id, "next_hop_id": hop}
                for source_id, target_id, hop in entries
            ],
            "count": len(entries),
        }
    if target is None:
        raise _refusal(
            "dst_id",
            "is required for one route: send src_id and dst_id for a route, or destinations for"
            " the routing table",
            reason="missing_argument",
        )
    if source is None:
        raise _refusal("src_id", "is required for one route", reason="missing_argument")
    route = _by_engine(
        "src_id",
        ("min_capacity_mbps",),
        lambda: solve_isl_route(
            edges, source, target, objective=objective, min_capacity_mbps=floor
        ),
    )
    if route is None:
        return {"route": None}
    _answered(route.total_delay_s)
    # From a satellite to itself the route has no link, so its capacity has no limit: JSON has
    # no infinity to write that with, and the answer says null.
    capacity = route.min_capacity_mbps if math.isfinite(route.min_capacity_mbps) else None
    return {
        "route": {
            "src_id": route.src_id,
            "dst_id": route.dst_id,
            "hops": list(route.hops),
            "total_delay_s": route.total_delay_s,
            "min_capacity_mbps": capacity,
        }
    }


def _steer_satellite_beam(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """One of the satellite figures, by the action asked for. Nothing is read: not the gateway,
    not a file, not a clock."""
    action = _one_of(args, "action", _BEAM_ACTIONS)
    if action == "steer_uv":
        return _steer_uv(args)
    if action == "tracking_gain":
        return _tracking_gain(args)
    if action == "rain_attenuation":
        return _rain_attenuation(args)
    if action == "doppler_precomp":
        return _doppler_precomp(args)
    return _isl_route(args)


# ---------------------------------------------------------------------------
# ew_terrain_compute: the electronic-warfare and terrain figures, as the engine gives them
# ---------------------------------------------------------------------------


def _instant(args: dict[str, Any], name: str, *, default: float | None = None) -> float:
    """An instant or a length of time of a run: a finite number of seconds from its start."""
    return _number(args, name, default=default, low=0.0, high=_MAX_TIME_S)


def _band(args: dict[str, Any]) -> tuple[float, float]:
    """The edges of a band in hertz: the lower one not below zero, the upper one above it."""
    return (
        _number(args, "band_low_hz", low=0.0, high=_MAX_FREQUENCY_HZ),
        _number(args, "band_high_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ),
    )


def _sweep_band(args: dict[str, Any]) -> dict[str, Any]:
    """The band a sweep jammer fills at an instant of the run."""
    now = _instant(args, "sim_time_s")
    low, high = _band(args)
    width = _number(args, "sweep_bandwidth_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    period = _number(args, "sweep_period_s", low=0.0, low_open=True, high=_MAX_TIME_S)
    filled = _by_engine(
        "sweep_bandwidth_hz",
        ("sweep_bandwidth_hz", "sweep_period_s", "band_high_hz", "band_low_hz", "sim_time_s"),
        lambda: sweep_jammer_band(
            now, band_low_hz=low, band_high_hz=high, sweep_bandwidth_hz=width, sweep_period_s=period
        ),
    )
    _answered(filled)
    return {"low_hz": filled[0], "high_hz": filled[1]}


def _reactive_active(args: dict[str, Any]) -> dict[str, Any]:
    """Whether a reactive jammer is on the air at an instant of the run."""
    now = _instant(args, "sim_time_s")
    detected = _instant(args, "signal_detected_at_s")
    reaction = _instant(args, "reaction_delay_s")
    dwell = _number(args, "dwell_s", low=0.0, low_open=True, high=_MAX_TIME_S)
    active = _by_engine(
        "dwell_s",
        ("dwell_s", "reaction_delay_s", "signal_detected_at_s", "sim_time_s"),
        lambda: reactive_jammer_active(
            now, signal_detected_at_s=detected, reaction_delay_s=reaction, dwell_s=dwell
        ),
    )
    return {"active": active}


def _follower_band(args: dict[str, Any]) -> dict[str, Any]:
    """The band a follower jammer fills about where it believes a signal to be."""
    centre = _number(args, "detected_center_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    width = _number(args, "jam_bandwidth_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    error = _number(
        args, "tracking_error_hz", default=0.0, low=-_MAX_FREQUENCY_HZ, high=_MAX_FREQUENCY_HZ
    )
    filled = _by_engine(
        "detected_center_hz",
        ("jam_bandwidth_hz", "tracking_error_hz"),
        lambda: follower_jammer_band(centre, jam_bandwidth_hz=width, tracking_error_hz=error),
    )
    _answered(filled)
    return {"low_hz": filled[0], "high_hz": filled[1]}


def _fhss_channel(args: dict[str, Any]) -> dict[str, Any]:
    """Where a frequency hopper calls in a slot."""
    slot = _integer(args, "slot_index", at_least=0, at_most=_MAX_INT64)
    seed = _integer(args, "seed", at_least=0, at_most=_MAX_INT64)
    channels = _integer(args, "num_channels", at_least=1, at_most=_MAX_INT64)
    low, high = _band(args)
    channel = _by_engine(
        "num_channels",
        ("num_channels", "band_low_hz", "band_high_hz", "slot_index", "seed"),
        lambda: fhss_channel_hz(
            slot, seed=seed, band_low_hz=low, band_high_hz=high, num_channels=channels
        ),
    )
    _answered(channel)
    return {"channel_hz": channel}


def _fhss_collision(args: dict[str, Any]) -> dict[str, Any]:
    """The share of a hopper's channels a jammer holds."""
    channels = _integer(args, "num_channels", at_least=1, at_most=_MAX_INT64)
    jammed = _integer(args, "jammed_channels", at_least=-_MAX_INT64, at_most=_MAX_INT64)
    share = _by_engine(
        "num_channels",
        ("num_channels", "jammed_channels"),
        lambda: fhss_collision_probability(channels, jammed),
    )
    _answered(share)
    return {"collision_probability": share}


def _dsss_gain(args: dict[str, Any]) -> dict[str, Any]:
    """How much a direct sequence raises a signal above interference, in decibels."""
    chips = _number(args, "chip_rate_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    symbols = _number(args, "symbol_rate_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    gain = _by_engine(
        "chip_rate_hz",
        ("chip_rate_hz", "symbol_rate_hz"),
        lambda: dsss_processing_gain_db(chips, symbols),
    )
    _answered(gain)
    return {"processing_gain_db": gain}


def _lpi_detection(args: dict[str, Any]) -> dict[str, Any]:
    """A radiometer's chance of finding a signal."""
    level = _number(args, "rx_snr_db", low=-_MAX_SNR_DB, high=_MAX_SNR_DB)
    seconds = _number(args, "integration_time_s", low=0.0, low_open=True, high=_MAX_TIME_S)
    hertz = _number(args, "bandwidth_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    alarms = _number(
        args, "false_alarm_rate", default=1e-6, low=0.0, low_open=True, high=1.0, high_open=True
    )
    chance = _by_engine(
        "rx_snr_db",
        ("rx_snr_db", "integration_time_s", "bandwidth_hz", "false_alarm_rate"),
        lambda: lpi_detection_probability(level, seconds, hertz, false_alarm_rate=alarms),
    )
    _answered(chance)
    return {"detection_probability": chance}


def _terrain_los(args: dict[str, Any]) -> dict[str, Any]:
    """What the ground does to the line of sight between two antennas, and the ground under each
    of them."""
    table = _heights(args)
    step = _number(args, "step_m", low=0.0, low_open=True, high=1e7)
    origin = _pair(args, "origin_xy_m", default=(0.0, 0.0))
    nodata = _number_or_none(args, "nodata")
    grid = _by_engine(
        "elevations_m",
        ("origin_xy_m", "step_m", "nodata"),
        lambda: DemGrid(np.asarray(table, dtype=np.float64), origin, step, nodata),
    )
    transmitter = _vector(args, "tx_pos_m", at_most=_MAX_POSITION_M)
    receiver = _vector(args, "rx_pos_m", at_most=_MAX_POSITION_M)
    frequency = _number(args, "freq_hz", low=0.0, low_open=True, high=_MAX_FREQUENCY_HZ)
    samples = _integer(args, "num_samples", default=64, at_least=2, at_most=MAX_TERRAIN_SAMPLES)
    earth = _number(args, "k_factor", default=4.0 / 3.0, low=_LOWEST_EARTH_FACTOR, high=1e6)
    under_transmitter = _by_engine(
        "tx_pos_m", (), lambda: sample_elevation_m(grid, transmitter[0], transmitter[1])
    )
    under_receiver = _by_engine(
        "rx_pos_m", (), lambda: sample_elevation_m(grid, receiver[0], receiver[1])
    )
    loss = _by_engine(
        "elevations_m",
        ("rx_pos_m", "tx_pos_m"),
        lambda: terrain_los_loss(
            grid,
            transmitter,
            receiver,
            frequency,
            num_samples=samples,
            k_factor=earth,
        ),
    )
    _answered(loss)
    return {
        "is_los": loss.is_los,
        "max_obstruction_m": loss.max_obstruction_m,
        "diffraction_loss_db": loss.diffraction_loss_db,
        "ground_at_tx_m": under_transmitter,
        "ground_at_rx_m": under_receiver,
    }


def _ew_terrain_compute(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """One of the electronic-warfare or terrain figures, by the action asked for. Nothing is read:
    not the gateway, not a file, not a clock, not a random number."""
    action = _one_of(args, "action", _EW_ACTIONS)
    if action == "terrain_los":
        return _terrain_los(args)
    readings: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "sweep_band": _sweep_band,
        "reactive_active": _reactive_active,
        "follower_band": _follower_band,
        "fhss_channel": _fhss_channel,
        "fhss_collision": _fhss_collision,
        "dsss_gain": _dsss_gain,
        "lpi_detection": _lpi_detection,
    }
    return readings[action](args)


# ---------------------------------------------------------------------------
# The tools as a client sees them
# ---------------------------------------------------------------------------


def _schema(properties: dict[str, Any], required: Sequence[str]) -> dict[str, Any]:
    """The input schema of a tool: an object of ``properties``, of which ``required`` must be
    sent."""
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return schema


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


def _numbered(
    description: str,
    *,
    low: float | None = None,
    high: float | None = None,
    low_open: bool = False,
    high_open: bool = False,
    default: float | int | None = None,
    kind: str = "number",
) -> dict[str, Any]:
    """A number, or with ``kind`` an integer, inside the bounds the tool reads it with."""
    rules: dict[str, Any] = {}
    if low is not None:
        rules["exclusiveMinimum" if low_open else "minimum"] = low
    if high is not None:
        rules["exclusiveMaximum" if high_open else "maximum"] = high
    if default is not None:
        rules["default"] = default
    return {"type": kind, "description": description, **rules}


def _place(description: str) -> dict[str, Any]:
    """A position or a velocity: three numbers, in metres or in metres a second."""
    return {
        "type": "array",
        "description": description,
        "items": {"type": "number"},
        "minItems": 3,
        "maxItems": 3,
    }


def _action(description: str, allowed: Sequence[str]) -> dict[str, Any]:
    return {"type": "string", "description": description, "enum": list(allowed)}


_CSV = (
    "The CSV of a walk test itself: one line of headers and one line for each reading, of at most"
    f" {MAX_CSV_BYTES // 1024 // 1024} MiB of UTF-8, and never a path. It needs a column of"
    " timestamps, a position in degrees or in metres, and a reading of rsrp_dbm for the walk to be"
    " fitted to anything."
)


def _mapping_properties() -> dict[str, Any]:
    """The arguments ``attach_measured_walk`` shares with ``map_walk_csv``, declared as that tool
    declares them."""
    return {
        "stream_id": _property(
            "string",
            "The stream the measured walk belongs to. Where field_id is left out, the walk is"
            " named after it.",
            default=_DEFAULT_STREAM_ID,
        ),
        "column_map": _property(
            "object",
            "For each field of a reading, the header of the column that holds it: timestamp, lon,"
            " lat, alt, x, y, z, object_id, dst_node_id, rsrp_dbm, sinr_db, path_loss_db,"
            " ref_signal_power_dbm or noise_plus_interference_dbm. A field left out is found by"
            " its header.",
        ),
        "node_id_map": _property(
            "object",
            "For each id the CSV gives an object, the canonical node it names. An id left out"
            " keeps its own name.",
        ),
        "origin_lon_lat": {
            "type": "array",
            "description": (
                "The longitude and the latitude, in degrees, from which a position in degrees is"
                " measured: [lon_deg, lat_deg]. Where it is left out, the position of the first"
                " reading is taken."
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
            "string", "The destination of every link row, where the CSV names none."
        ),
        "default_height_m": _property(
            "number",
            "How high a reading stands, in metres, where the CSV names no height.",
            default=_DEFAULT_WALK_HEIGHT_M,
        ),
        "time_origin_iso": _property(
            "string",
            "The instant a numeric timestamp counts its seconds from, written as ISO-8601 text.",
            default=_DEFAULT_TIME_ORIGIN,
        ),
        "source_note": _property(
            "string",
            "What the caller says of the source of the readings, kept with the walk in front of"
            " the mapping's own note.",
            default="",
        ),
    }


def register_modeling_tools(server: McpServer) -> None:
    """Register the seven modeling tools on ``server``.

    Each is registered under its own name. The server keeps a copy of every input schema, and the
    schemas are made here for the server being registered, so two servers share nothing.
    """
    server.register_tool(
        ToolSpec(
            name="attach_measured_walk",
            description=(
                "Attach the readings of a walk test to a Twin Venue, as a measured walk that a new"
                " version of the venue ships: this is what calibrate_field fits a coverage field"
                " to. The CSV is mapped as map_walk_csv maps it, with the same arguments, and"
                " nothing is read from the host. The walk is stored under the digest of its bytes"
                " and named in precomputed_fields of the venue under new_version; the version that"
                " version names is left as it is, and a version already stored is never replaced"
                " (409). The venue must be one the signed-in user may add a version to: another"
                " user's is not found (404), and one the platform ships is for an Administrator"
                " alone (403). A walk the venue already ships under the same field_id is refused."
                " Then call calibrate_field with venue_id, asset_id as field_id, asset_version as"
                " asset_version, and field_id naming a coverage field of this venue."
            ),
            input_schema=_schema(
                {
                    "venue_id": _property("string", "The id of the venue the walk is attached to."),
                    "version": _property(
                        "string", "The stored version of the venue the readings belong with."
                    ),
                    "new_version": _property(
                        "string",
                        "What the new version of the venue is called, which ships the walk. It must"
                        " be a version that is not stored yet.",
                    ),
                    "csv_text": _property("string", _CSV),
                    "raw_csv": _property(
                        "string",
                        "The CSV itself, under another name: send it as csv_text or as raw_csv,"
                        " not both.",
                    ),
                    "field_id": _property(
                        "string",
                        "The id the walk is given among the venue's precomputed_fields, and what"
                        " calibrate_field takes as asset_id. Where it is left out, the walk is"
                        " named after its stream.",
                    ),
                    "name": _property(
                        "string", "A name for the walk, as the venue lists it.", default=""
                    ),
                    **_mapping_properties(),
                },
                ("venue_id", "version", "new_version"),
            ),
            handler=_attach_measured_walk,
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_snapshot",
            description=(
                "Save, list, read or delete the snapshots of a Twin session, as the gateway does"
                " over HTTP. save takes session_id and name, and may take sim_time_s, run_id (a run"
                " the store holds) and state, and answers with the snapshot; list takes session_id"
                " and answers its snapshots in virtual-time order; get and delete take snapshot_id."
                " Only the signed-in user's own sessions and snapshots are found (404 for any"
                " other, and for the platform's unless the caller is an Administrator), and only"
                " their owner or an Administrator may save into a session."
            ),
            input_schema=_schema(
                {
                    "action": _action(
                        "What to do with the snapshots of a session.", _SNAPSHOT_ACTIONS
                    ),
                    "session_id": _property(
                        "string", "The session whose snapshots are listed or saved into."
                    ),
                    "snapshot_id": _property("string", "The snapshot that is read or deleted."),
                    "name": _property("string", "What the saved snapshot is called."),
                    "sim_time_s": _numbered(
                        "The moment of virtual time the snapshot is saved at, in seconds.",
                        low=0.0,
                        default=0.0,
                    ),
                    "run_id": _property(
                        "string", "The run whose results were on screen when it was saved."
                    ),
                    "state": _property(
                        "object",
                        "What was on screen at that moment, as the caller keeps it: the view, its"
                        " zoom and what was selected.",
                    ),
                },
                ("action",),
            ),
            handler=_manage_snapshot,
        )
    )
    server.register_tool(
        ToolSpec(
            name="restore_site",
            description=(
                "Put the Live Site of a session's scene back as the venue's factory default has it,"
                " and say whether it was already there. What belongs to the site is never changed"
                " through the tools, so there is normally nothing to put back. A session of another"
                " user is not found (404), and one whose venue has no Live Site is refused (422)."
            ),
            input_schema=_schema(
                {"session_id": _property("string", "The session whose site is restored.")},
                ("session_id",),
            ),
            handler=_restore_site,
        )
    )
    server.register_tool(
        ToolSpec(
            name="upload_gltf",
            description=(
                "Store a glTF 2.0 appearance model, or read how large a stored one is. upload takes"
                " data_base64, the model's bytes as Base64 text (a .glb container or a .gltf JSON"
                " document, of at most 8 MiB once decoded), and filename, which says which of the"
                " two forms it is in; nothing is read from the host. It answers where the model is"
                " kept, the sha256 of its bytes and their size. meta takes sha256 and answers the"
                " size alone: the model's bytes are never sent back (404 where none is stored under"
                " that digest). Only a glTF 2.0 document is stored: a web page or a script is"
                " refused (400)."
            ),
            input_schema=_schema(
                {
                    "action": _action(
                        "Whether to store a model or to read the size of one stored.", _GLTF_ACTIONS
                    ),
                    "data_base64": _property(
                        "string",
                        "The model's bytes as Base64 text: the standard alphabet, padded, and"
                        " nothing else in it. Never a path.",
                    ),
                    "filename": _property(
                        "string",
                        "The model's file name, ending in .glb or .gltf: a plain name, with no"
                        " folder in it.",
                    ),
                    "sha256": _property(
                        "string", "The digest a stored model is named by: 64 hexadecimal digits."
                    ),
                },
                ("action",),
            ),
            handler=_upload_gltf,
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_terminology",
            description=(
                "Keep the vocabularies of the platform: for each canonical term, what a subject's"
                " own words call it. list answers the vocabularies the signed-in user may read;"
                " save takes profile, a TerminologyProfile, and stores it as theirs (as the"
                " platform's when an Administrator saves it); get takes profile_id and version. A"
                " vocabulary of another user is not found (404) and is in nobody else's listing."
            ),
            input_schema=_schema(
                {
                    "action": _action("What to do with the vocabularies.", _TERMINOLOGY_ACTIONS),
                    "profile": _property(
                        "object",
                        "The vocabulary to store, as a TerminologyProfile: profile_id, version,"
                        " name, description and aliases, each alias a label of one canonical term."
                        " No term but User is called a user.",
                    ),
                    "profile_id": _property("string", "The id of the vocabulary that is read."),
                    "version": _property("string", "The version of the vocabulary that is read."),
                },
                ("action",),
            ),
            handler=_manage_terminology,
        )
    )
    _register_computing_tools(server)


def _register_computing_tools(server: McpServer) -> None:
    """Register the two tools that only compute, marked as reading nothing."""
    server.register_tool(
        ToolSpec(
            name="steer_satellite_beam",
            description=(
                "Compute what the engine's pure satellite modules give, from arguments alone: read"
                " nothing of the gateway and of the host, and change nothing. steer_uv gives the"
                " (u, v) of a satellite's UV plane that a beam points at to reach a target on the"
                " ground, tilted no further than max_off_nadir_deg. tracking_gain gives the gain of"
                " a dish on the ground that follows a satellite, or says the satellite is below the"
                " elevation it follows. rain_attenuation gives the attenuation of rain on a slant"
                " path, doppler_precomp the carrier that pre-compensates a link's Doppler shift."
                " isl_route gives one route over a snapshot of inter-satellite links when src_id"
                " and dst_id are sent, and the next hop of every satellite towards each of"
                " destinations when destinations is sent instead: never both, never neither. The"
                " same arguments always give the same answer. An argument outside its range is"
                " refused with 400."
            ),
            input_schema=_schema(
                {
                    "action": _action("Which figure to compute.", _BEAM_ACTIONS),
                    "satellite_position_m": _place(
                        "The satellite's position in metres, in the frame fixed to the Earth:"
                        " [x, y, z], each of at most 1e10 in size."
                    ),
                    "satellite_velocity_mps": _place(
                        "The satellite's velocity in metres a second, in the same frame. It must"
                        " move the satellite across the sky, not along the line to the centre of"
                        " the Earth."
                    ),
                    "target_position_m": _place(
                        "Where the beam is to reach, in metres in the same frame: apart from the"
                        " satellite, and on the Earth's side of it."
                    ),
                    "max_off_nadir_deg": _numbered(
                        "The furthest a beam may be tilted from the nadir, in degrees. A target"
                        " farther off is approached only to this angle.",
                        low=0.0,
                        high=90.0,
                        high_open=True,
                        default=60.0,
                    ),
                    "ground_position_m": _place(
                        "Where the station that follows the satellite stands, in metres in the"
                        " frame fixed to the Earth."
                    ),
                    "max_gain_db": _numbered(
                        "The dish's greatest gain, in dBi.", low=-_MAX_GAIN_DB, high=_MAX_GAIN_DB
                    ),
                    "half_power_beamwidth_deg": _numbered(
                        "The width of the dish's beam at half power, in degrees.",
                        low=0.0,
                        low_open=True,
                        high=180.0,
                        high_open=True,
                    ),
                    "pointing_error_deg": _numbered(
                        "How far the dish's pointing is out, in degrees.",
                        low=0.0,
                        high=180.0,
                        default=0.0,
                    ),
                    "min_elevation_deg": _numbered(
                        "The least elevation, in degrees, at which the station follows a"
                        " satellite.",
                        low=-90.0,
                        high=90.0,
                        default=0.0,
                    ),
                    "freq_ghz": _numbered(
                        "The frequency of the link, in GHz.", low=0.1, high=100.0
                    ),
                    "rain_rate_mm_h": _numbered(
                        "How hard it rains, in millimetres an hour.", low=0.0, high=500.0
                    ),
                    "elevation_deg": _numbered(
                        "The elevation of the satellite as the station sees it, in degrees: above"
                        " the horizon, up to the zenith.",
                        low=_LOWEST_ELEVATION_DEG,
                        high=90.0,
                    ),
                    "rain_height_km": _numbered(
                        "How high the rain reaches, in kilometres.",
                        low=0.0,
                        high=_MAX_HEIGHT_KM,
                        default=3.0,
                    ),
                    "station_height_km": _numbered(
                        "How high the station stands, in kilometres.",
                        low=0.0,
                        high=_MAX_HEIGHT_KM,
                        default=0.0,
                    ),
                    "polarization_tilt_deg": _numbered(
                        "The tilt of the polarisation, in degrees: 0 is horizontal, 90 vertical"
                        " and 45, the default, circular.",
                        low=-90.0,
                        high=90.0,
                        default=45.0,
                    ),
                    "carrier_freq_hz": _numbered(
                        "The nominal carrier frequency of the link, in hertz.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "radial_velocity_mps": _numbered(
                        "The rate at which the range of the link closes, in metres a second: it"
                        " is strictly less than the speed of light in size.",
                        low=-SPEED_OF_LIGHT_MPS,
                        high=SPEED_OF_LIGHT_MPS,
                        low_open=True,
                        high_open=True,
                    ),
                    "velocity_estimate_error_mps": _numbered(
                        "By how much the link's true radial velocity exceeds the estimate, in"
                        " metres a second: strictly less than the speed of light in size.",
                        low=-SPEED_OF_LIGHT_MPS,
                        high=SPEED_OF_LIGHT_MPS,
                        low_open=True,
                        high_open=True,
                        default=0.0,
                    ),
                    "edges": {
                        "type": "array",
                        "description": (
                            "The snapshot of inter-satellite links: at most"
                            f" {MAX_ISL_EDGES} objects joining at most {MAX_ISL_NODES} satellites,"
                            ' each {"src_id", "dst_id", "delay_s", "capacity_mbps"} and optionally'
                            ' "link_up" (false for a link that is down).'
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "src_id": {
                                    "type": "string",
                                    "description": "The satellite the link leaves.",
                                },
                                "dst_id": {
                                    "type": "string",
                                    "description": "The satellite it leads to.",
                                },
                                "delay_s": {
                                    "type": "number",
                                    "description": "The time a signal takes over it, in seconds.",
                                },
                                "capacity_mbps": {
                                    "type": "number",
                                    "description": "What it carries, in megabits a second.",
                                },
                                "link_up": {
                                    "type": "boolean",
                                    "description": "Whether the link stands. True where left out.",
                                    "default": True,
                                },
                            },
                            "required": ["src_id", "dst_id", "delay_s", "capacity_mbps"],
                        },
                    },
                    "src_id": _property(
                        "string", "Where one route starts: the id of a satellite of the snapshot."
                    ),
                    "dst_id": _property(
                        "string", "Where one route ends: the id of a satellite of the snapshot."
                    ),
                    "destinations": {
                        "type": "array",
                        "description": (
                            "The satellites the routing table is given towards, by id: at most"
                            f" {MAX_ISL_DESTINATIONS} of them. Send this alone for the table."
                        ),
                        "items": {"type": "string", "minLength": 1},
                        "maxItems": MAX_ISL_DESTINATIONS,
                    },
                    "objective": {
                        "type": "string",
                        "description": (
                            "What a route is chosen for: min_delay, the least delay over its"
                            " links; or min_hops, the fewest links and among those the least delay."
                        ),
                        "enum": list(_ISL_OBJECTIVES),
                        "default": "min_delay",
                    },
                    "min_capacity_mbps": _numbered(
                        "A route is made only of links that carry at least this, in megabits a"
                        " second.",
                        low=0.0,
                        high=_MAX_CAPACITY_MBPS,
                        default=0.0,
                    ),
                },
                ("action",),
            ),
            handler=_steer_satellite_beam,
            annotations=dict(_READ_ONLY),
        )
    )
    _register_terrain_tool(server)


def _register_terrain_tool(server: McpServer) -> None:
    """Register ``ew_terrain_compute``, which only computes."""
    frequency = f"above 0 and at most {_MAX_FREQUENCY_HZ:g} hertz"
    seconds = "in seconds, from 0 up to a billion"
    server.register_tool(
        ToolSpec(
            name="ew_terrain_compute",
            description=(
                "Compute what the engine's pure electronic-warfare and terrain modules give, from"
                " arguments alone: read nothing of the gateway and of the host, and change nothing."
                " sweep_band gives the band a sweep jammer fills at an instant; reactive_active"
                " whether a reactive jammer is then on the air; follower_band the band a follower"
                " jammer fills about a signal; fhss_channel where a frequency hopper calls in a"
                " slot; fhss_collision the share of its channels a jammer holds; dsss_gain the"
                " processing gain of a direct sequence; lpi_detection a radiometer's chance of"
                " finding a signal. terrain_los follows a path between two antennas over a table of"
                " ground heights and says whether they see each other and what the ground costs"
                " them, with the height of the ground under each. The same arguments always give"
                " the same answer. An argument outside its range is refused with 400."
            ),
            input_schema=_schema(
                {
                    "action": _action("Which figure to compute.", _EW_ACTIONS),
                    "sim_time_s": _numbered(
                        f"An instant of the run, {seconds}.", low=0.0, high=_MAX_TIME_S
                    ),
                    "band_low_hz": _numbered(
                        "The lower edge of a band, in hertz: not below zero.",
                        low=0.0,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "band_high_hz": _numbered(
                        "The upper edge of a band, in hertz: above the lower edge.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "sweep_bandwidth_hz": _numbered(
                        "How wide the swept band is, in hertz: no wider than the band swept.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "sweep_period_s": _numbered(
                        "How long the sweep takes to cross the band once, in seconds.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_TIME_S,
                    ),
                    "signal_detected_at_s": _numbered(
                        "When the jammer heard a signal, in seconds.", low=0.0, high=_MAX_TIME_S
                    ),
                    "reaction_delay_s": _numbered(
                        "How long the jammer takes to react, in seconds.", low=0.0, high=_MAX_TIME_S
                    ),
                    "dwell_s": _numbered(
                        "How long the jammer stays on the air, in seconds.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_TIME_S,
                    ),
                    "detected_center_hz": _numbered(
                        "Where the jammer detected the signal, in hertz.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "jam_bandwidth_hz": _numbered(
                        "How wide the jammer's band is, in hertz.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "tracking_error_hz": _numbered(
                        "How far the jammer's tracking is out, in hertz: towards higher frequencies"
                        " where positive.",
                        low=-_MAX_FREQUENCY_HZ,
                        high=_MAX_FREQUENCY_HZ,
                        default=0.0,
                    ),
                    "slot_index": _numbered(
                        "The slot the hopper is in, counted from the start of the run.",
                        kind="integer",
                        low=0,
                        high=_MAX_INT64,
                    ),
                    "seed": _numbered(
                        "The seed of the hopper, as a scenario gives it.",
                        kind="integer",
                        low=0,
                        high=_MAX_INT64,
                    ),
                    "num_channels": _numbered(
                        "How many channels the hopper calls on.",
                        kind="integer",
                        low=1,
                        high=_MAX_INT64,
                    ),
                    "jammed_channels": _numbered(
                        "How many of the hopper's channels the jammer holds: a count below zero"
                        " jams nothing and one above the number of channels jams everything.",
                        kind="integer",
                        low=-_MAX_INT64,
                        high=_MAX_INT64,
                    ),
                    "chip_rate_hz": _numbered(
                        "The chip rate of the direct sequence, in hertz: at least the symbol rate.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "symbol_rate_hz": _numbered(
                        "The symbol rate before spreading, in hertz.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "rx_snr_db": _numbered(
                        "The signal-to-noise ratio the radiometer receives, in decibels.",
                        low=-_MAX_SNR_DB,
                        high=_MAX_SNR_DB,
                    ),
                    "integration_time_s": _numbered(
                        "How long the radiometer integrates, in seconds.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_TIME_S,
                    ),
                    "bandwidth_hz": _numbered(
                        f"The band the radiometer measures the power in, {frequency}.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "false_alarm_rate": _numbered(
                        "The chance that the radiometer reports a signal where there is none.",
                        low=0.0,
                        low_open=True,
                        high=1.0,
                        high_open=True,
                        default=1e-6,
                    ),
                    "elevations_m": {
                        "type": "array",
                        "description": (
                            "The height of the ground at the samples of a square grid, in metres:"
                            " an array of rows, each with as many heights as the first, of at most"
                            f" {MAX_DEM_SIDE} rows by {MAX_DEM_SIDE} columns. elevations_m[row]"
                            "[column] is the height at origin_xy_m + (column, row) * step_m."
                        ),
                        "items": {"type": "array", "items": {"type": "number"}},
                        "maxItems": MAX_DEM_SIDE,
                    },
                    "origin_xy_m": {
                        "type": "array",
                        "description": (
                            "Where the grid's first sample stands, in metres: [x_m, y_m]."
                        ),
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "default": [0.0, 0.0],
                    },
                    "step_m": _numbered(
                        "How far apart the samples of the grid stand, in metres.",
                        low=0.0,
                        low_open=True,
                        high=1e7,
                    ),
                    "nodata": {
                        "type": ["number", "null"],
                        "description": (
                            "A height that marks a sample with none of its own, where the grid has"
                            " one. The ground is not read at such a sample nor between it and its"
                            " neighbours."
                        ),
                    },
                    "tx_pos_m": _place(
                        "Where the transmitting antenna stands: [x, y, z] in metres, its height"
                        " above the zero of the grid's heights, over the grid."
                    ),
                    "rx_pos_m": _place("Where the receiving antenna stands, in the same terms."),
                    "freq_hz": _numbered(
                        f"The frequency of the path, {frequency}.",
                        low=0.0,
                        low_open=True,
                        high=_MAX_FREQUENCY_HZ,
                    ),
                    "num_samples": _numbered(
                        "At how many evenly spaced places between the antennas the ground is read"
                        " along the path, besides wherever it crosses a line of the grid.",
                        kind="integer",
                        low=2,
                        high=MAX_TERRAIN_SAMPLES,
                        default=64,
                    ),
                    "k_factor": _numbered(
                        "The factor by which the Earth is taken as more effective than its radius,"
                        " as the atmosphere bends the path: 4/3 for a standard atmosphere.",
                        low=_LOWEST_EARTH_FACTOR,
                        high=1e6,
                        default=4.0 / 3.0,
                    ),
                },
                ("action",),
            ),
            handler=_ew_terrain_compute,
            annotations=dict(_READ_ONLY),
        )
    )
