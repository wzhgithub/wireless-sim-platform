"""The scenario-composition tool of the MCP server: a scene from what the caller declares.

``compose_scenario`` is a thin adapter over
:func:`~wsim.scene_builders.scenario_composer.compose_scenario` and over what the gateway's twin
gateway already stores. The composer builds the scene — the nodes, the ``Logical Link`` s, the
traffic, the jammers and the ``Control Policy Plugin`` s — and judges the declaration; the twin
gateway judges who may read a venue and what may be stored. Nothing of either is written a second
time here.

**Who sees what.** A venue that belongs to another user is not found (404) for everybody else but
an Administrator, exactly as over HTTP. A scene is stored for the signed-in user, or for the
platform by an Administrator, and one that changes what belongs to a ``Live Site`` is refused (403
``SITE_BOUNDARY_LOCKED``). The gateway's own checks carry all of this, and their refusals travel
to the caller as they were raised.

**What is stored.** Nothing, unless ``save`` is true. A scene composed without a venue stands in
one made round its nodes, which the tool stores before the scene that names it. A venue the
caller sends as a document is not stored by this tool: it must already be in the store for its
scene to be.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused
with ``SCHEMA_VALIDATION_ERROR`` (400) before anything is composed, and the refusal names the
argument. An argument sent as ``null`` counts as one that was not sent. A ``bool`` is never read
as a number or as a seed, and a seed is at most the largest integer of 64 bits. A document — the
declaration or the venue — is refused wherever in it lies a string that cannot be written as
UTF-8, a key that is not text, a whole number too long for a 64-bit integer, a number that is NaN
or infinite, or an object or an array that holds itself: none of them can be written as JSON, and
the last cannot even be walked to its end without a care. What the composer refuses in a
declaration that can be read is the composer's own refusal, passed on as it was raised: its
``details`` name a ``reason``.

Nothing is kept between calls: the module holds its functions and read-only tables alone, the
input schema is made for the server that registers the tool, and a call works only from the
context and the arguments it was given.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from wsim.contracts import (
    ForbiddenError,
    ResourceNotFoundError,
    SchemaValidationError,
    TwinVenue,
    TwinVenueRef,
    sha256_canonical,
)
from wsim.mcp import McpContext, McpServer, ToolSpec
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

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.gateway.service import GatewayService

__all__ = ["register_compose_tools"]

#: The largest whole number a signed 64-bit integer holds. A seed is at most this, and no whole
#: number of a document may be longer, since the store keeps what a document declares in one.
_MAX_INT64 = (1 << 63) - 1
#: The seed of a scene's random streams where the caller names none: the composer's own.
_DEFAULT_SEED = 1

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


def _saying(name: str, value: Any) -> str:
    """A value that is text, says something and can be written as UTF-8."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(name, "must be UTF-8 text", reason="not_utf8") from None
    if not value.strip():
        raise _refusal(name, "must be a non-empty string", reason="empty")
    return value


def _text_or_none(args: dict[str, Any], name: str) -> str | None:
    """A text argument that says something where it is sent: ``None`` when it is not."""
    value = _sent(args, name)
    return None if value is None else _saying(name, value)


def _written(whole: int) -> str:
    """``whole`` as a message writes it: in digits or, where it has more digits than Python
    writes out for an integer, by how many bits it has."""
    if abs(whole) <= _MAX_INT64:
        return str(whole)
    return f"an integer with {whole.bit_length()} bits"


def _integer(args: dict[str, Any], name: str, *, default: int, at_least: int, at_most: int) -> int:
    """The integer argument ``name`` inside its bounds, which a ``bool`` never is; ``default``
    when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong_type(name, value, "an integer")
    if not at_least <= value <= at_most:
        raise _refusal(
            name,
            f"must be at least {at_least} and at most {at_most}, not {_written(value)}",
            reason="out_of_range",
            minimum=at_least,
            maximum=at_most,
        )
    return value


def _flag(args: dict[str, Any], name: str, *, default: bool) -> bool:
    """The boolean argument ``name``: ``default`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _wrong_type(name, value, "a boolean")
    return value


def _utf8(argument: str, text: str) -> None:
    """Refuse ``text`` where it cannot be written as UTF-8: a JSON escape can carry a lone
    surrogate, and it can be written neither into an answer nor into the store."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(
            argument, "holds a string that is not UTF-8 text", reason="not_utf8"
        ) from None


def _entered(argument: str, container: Any, holders: set[int]) -> None:
    """Take note of a container the walk has entered, and refuse one that holds itself."""
    if id(container) in holders:
        raise _refusal(
            argument,
            "holds an object or an array that contains itself, and a document is a tree",
            reason="cyclic",
        )
    holders.add(id(container))


def _walked(argument: str, value: Any) -> None:
    """Refuse, wherever it lies in ``value``, what a document cannot hold.

    A document arrives as text, and a JSON escape can still carry a lone surrogate; a cycle, a
    key that is not text, a whole number too long for a 64-bit integer and a number that is not
    finite cannot be written as JSON at all. Each is refused here as the fault of ``argument``,
    before anything parses the document.

    The walk keeps a stack of its own and recurses not at all, so that a document nested
    arbitrarily deep is read to its end. ``holders`` holds the containers on the path from the
    document down to the one being read, and no others: a container is refused for holding
    itself only when it is its own ancestor, and not when two nodes merely stand on one and the
    same list.
    """
    stack: list[tuple[Any, bool]] = [(value, True)]
    holders: set[int] = set()
    while stack:
        item, entering = stack.pop()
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
            holders.discard(id(item))  # the last of a container's content has been read
        elif isinstance(item, dict):
            _entered(argument, item, holders)
            stack.append((item, False))
            if any(not isinstance(key, str) for key in item):
                raise _refusal(
                    argument,
                    "holds a key that is not text",
                    reason="wrong_type",
                    expected="string",
                )
            stack.extend((child, True) for child in (*item.keys(), *item.values()))
        elif isinstance(item, (list, tuple)):
            _entered(argument, item, holders)
            stack.append((item, False))
            stack.extend((child, True) for child in item)


def _document(args: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The object argument ``name`` as a document: ``None`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    _walked(name, value)
    return value


# ---------------------------------------------------------------------------
# The venue a scene stands in
# ---------------------------------------------------------------------------


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _venue(ctx: McpContext, args: dict[str, Any]) -> TwinVenue | None:
    """The ``Twin Venue`` the scene stands in, as the caller named it, or ``None``.

    A venue is named one way: as a document, or by ``venue_id`` with ``venue_version``, which the
    gateway reads for the caller — so a venue of anybody else's is not found (404). The version is
    never left to whichever is newest, since a scene is bound to one version of a venue by its
    digest.
    """
    document = _document(args, "venue")
    venue_id = _text_or_none(args, "venue_id")
    version = _text_or_none(args, "venue_version")
    if document is not None and (venue_id is not None or version is not None):
        raise _refusal(
            "venue_id" if venue_id is not None else "venue_version",
            "is given together with venue: name the venue as a document, or by venue_id with"
            " venue_version, and not both ways",
            reason="ambiguous_argument",
        )
    if venue_id is not None and version is not None:
        return _service(ctx).twin.get_venue(ctx.actor, venue_id, version).venue
    if venue_id is not None or version is not None:
        absent, partner = (
            ("venue_version", "venue_id") if version is None else ("venue_id", "venue_version")
        )
        raise _refusal(
            absent,
            f"is required together with {partner}: a scene is bound to one version of a venue",
            reason="missing_argument",
        )
    if document is None:
        return None
    try:
        return TwinVenue.model_validate(document)
    except ValidationError as error:
        # What the contract refuses is refused as a schema error that names the argument and
        # lists each field that is wrong and why, as the scene tools answer.
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]) or "venue",
                "message": str(item["msg"]),
                "type": str(item["type"]),
            }
            for item in error.errors(include_url=False)
        ]
        wrong = "; ".join(f"{item['field']}: {item['message']}" for item in errors)
        raise _refusal(
            "venue",
            f"is not a valid TwinVenue: {wrong}",
            reason="malformed",
            errors=errors,
        ) from None


# ---------------------------------------------------------------------------
# What the tool is an adapter of
# ---------------------------------------------------------------------------


def _compose_scenario(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A scene composed from the declaration the caller sent, stored where ``save`` says so."""
    spec = _document(args, "spec")
    if spec is None:
        raise _refusal("spec", "is required", reason="missing_argument")
    base_seed = _integer(args, "base_seed", default=_DEFAULT_SEED, at_least=0, at_most=_MAX_INT64)
    save = _flag(args, "save", default=False)
    venue = _venue(ctx, args)
    bundle = compose_scenario(spec, venue=venue, base_seed=base_seed)
    digest = sha256_canonical(bundle)
    if save:
        twin = _service(ctx).twin
        if venue is None:
            # A scene belongs to a version of a venue the library holds, so the venue made round
            # the scene is stored first, under the digest the scene names it by. If another user
            # already owns the default composed-* id, fall back to an actor-scoped bounding venue
            # so independent tenants never collide on identical declarations.
            synthesized = bounding_venue(bundle)
            try:
                twin.save_venue(ctx.actor, synthesized)
            except (ResourceNotFoundError, ForbiddenError):
                scoped = bounding_venue(bundle, owner_scope=ctx.actor.user_id)
                twin.save_venue(ctx.actor, scoped)
                bundle = bundle.model_copy(
                    update={
                        "venue": TwinVenueRef(
                            venue_id=scoped.venue_id,
                            version=scoped.version,
                            sha256=sha256_canonical(scoped),
                        )
                    }
                )
        kept = twin.save_scene(ctx.actor, bundle)
        bundle, digest = kept.bundle, kept.sha256
    # What the caller needs to find the scene again comes first, and the scene last. An answer
    # too large for the context budget is replaced by the start of its text, and this is what
    # that start then says.
    return {
        "saved": save,
        "digest": digest,
        "venue_id": bundle.venue.venue_id,
        "venue_version": bundle.venue.version,
        "bundle": bundle.model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# The tool as a client sees it
# ---------------------------------------------------------------------------


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


def _optional(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    """A property a declaration may leave out, or give as null: both are read as left out."""
    return {"type": [kind, "null"], "description": description, **rules}


def _entry(required: tuple[str, ...], properties: dict[str, Any]) -> dict[str, Any]:
    """One entry of a section of the declaration: an object of ``properties``, of which
    ``required`` must be given."""
    return {"type": "object", "required": list(required), "properties": properties}


def _declaration() -> dict[str, Any]:
    """The JSON Schema of a declaration: the keys the composer reads, each as the composer takes
    it. Its bounds are the composer's public ones, so the two do not drift apart.

    The schema says what a declaration holds and no more. A key the composer does not read is
    left to the composer to refuse, by name, as it reads the declaration.
    """
    macs = list(SUPPORTED_MAC_MODES)
    node = _entry(
        ("node_id", "role", "position_m", "center_freq_hz", "bandwidth_hz", "tx_power_dbm"),
        {
            "node_id": _property("string", "Names the node; no two nodes of a scene share an id."),
            "role": _property("string", "What the node is.", enum=list(SUPPORTED_ROLES)),
            "position_m": {
                "type": "array",
                "description": (
                    "Where the node stands: [x, y, z] in metres. In a venue, every node stands"
                    " inside its bounds."
                ),
                "items": {"type": "number"},
                "minItems": 3,
                "maxItems": 3,
            },
            "center_freq_hz": _property(
                "number", "The centre of the band of its Radio Interface.", exclusiveMinimum=0
            ),
            "bandwidth_hz": _property(
                "number",
                "How wide the band of its Radio Interface is; the band lies above zero hertz.",
                exclusiveMinimum=0,
            ),
            "tx_power_dbm": _property(
                "number",
                "The power the node sends with, in dBm. A node mounts one antenna, which serves"
                " to transmit and to receive, so it has no gain of its own to give.",
            ),
            "mac": {
                "description": (
                    "The MAC its Radio Interface mounts: tdma where left out, or another of the"
                    " four a composed node mounts — as the name alone, or as an object of mode"
                    " and the parameters the Engine Primitive's schema declares."
                ),
                "oneOf": [
                    {"type": "string", "enum": macs},
                    {
                        "type": "object",
                        "properties": {"mode": {"type": "string", "enum": macs}},
                        "required": ["mode"],
                    },
                    {"type": "null"},
                ],
            },
            "terminal_type": _optional(
                "string",
                "What kind of node it is, as the scene's metadata then says of it; derived from"
                " its role, its route and its speed where left out.",
            ),
            "route_id": _optional(
                "string",
                "A route of the venue, which the node walks from where it stands. Without a venue"
                " there is no route to name.",
            ),
            "speed_mps": _optional(
                "number",
                "How fast the node walks its route; the route's own speed where left out.",
                exclusiveMinimum=0,
            ),
            "noise_figure_db": _optional(
                "number",
                "The noise figure of the environment. Every node that gives it must give the same"
                " one.",
            ),
            "total_prbs": _optional(
                "integer",
                "Into how many Physical Resource Blocks a slot of the node's MAC is divided; the"
                " MAC's own count where left out.",
                minimum=1,
                maximum=MAX_TOTAL_PRBS,
            ),
            "ul_scheduler": _optional(
                "string",
                "How a station that grants the uplink, or a node that schedules its own queue,"
                " orders what it serves; each MAC names the orders it takes.",
            ),
            "slot_offset_s": _optional(
                "number", "Where the node's slot grid starts inside its slot.", minimum=0
            ),
            "antenna": {
                "type": ["object", "string", "null"],
                "description": "Optional antenna specification (isotropic or directional).",
            },
            "propagation": {
                "type": ["object", "null"],
                "description": "Optional per-interface propagation primitive override.",
            },
            "mobility": {
                "type": ["object", "null"],
                "description": (
                    "Optional mobility primitive (random_waypoint, linear, trajectory_trace)."
                ),
            },
            "interfaces": {
                "type": ["array", "null"],
                "description": (
                    "Optional multi-interface RadioInterface list overriding single rf0."
                ),
            },
            "orbit": {
                "type": ["object", "null"],
                "description": (
                    "Orbital slot claim (shell_id, plane_index, satellite_index) for satellites."
                ),
            },
            "metadata": {
                "type": ["object", "null"],
                "description": "Any other labels of the node, as text by text.",
                "additionalProperties": {"type": "string"},
            },
        },
    )
    return {
        "type": "object",
        "description": (
            "The declaration of the scene: what the composer reads, node by node. Every key but"
            " scenario_id, duration_s and nodes may be left out, or given as null."
        ),
        "required": ["scenario_id", "duration_s", "nodes"],
        "properties": {
            "scenario_id": _property(
                "string", "Names the scene and the scenario in it; a stored scene is listed by it."
            ),
            "duration_s": _property(
                "number",
                "How long the scene runs, in seconds.",
                exclusiveMinimum=0,
                maximum=MAX_DURATION_S,
            ),
            "title": _optional("string", "The name of the scene; the scenario id where left out."),
            "description": _optional(
                "string", "What the scene says of itself; nothing where left out."
            ),
            "version": _optional("string", "The version of the scenario; 1.0.0 where left out."),
            "deduplicate_profiles": _optional(
                "boolean",
                "Deduplicate identical NodeProfiles across nodes for large topologies.",
            ),
            "constellation_ref": _optional(
                "string",
                "Optional Constellation preset reference (e.g. starlink-gen1@1.0.0) for NTN.",
            ),
            "ground_origin": {
                "type": ["object", "null"],
                "description": (
                    "Optional WGS84 ground origin (latitude_deg, longitude_deg, altitude_m)."
                ),
            },
            "environment": {
                "type": ["object", "null"],
                "description": (
                    "The environment of the scene. Each is the contract's own value where left"
                    " out: path_loss_exponent (3), noise_figure_db (5), ambient_psd_dbm_hz"
                    " (-174), and reference_distance_m and reference_loss_db of the propagation"
                    " model."
                ),
                "properties": {
                    "path_loss_exponent": _property(
                        "number",
                        "The exponent of the log-distance path loss.",
                        minimum=1,
                        maximum=6,
                    ),
                    "noise_figure_db": _property("number", "The noise figure, in dB."),
                    "ambient_psd_dbm_hz": _property(
                        "number", "The ambient noise, in dBm per hertz."
                    ),
                    "reference_distance_m": _property(
                        "number", "The reference distance of the path loss, in metres."
                    ),
                    "reference_loss_db": _property(
                        "number", "The path loss at the reference distance, in dB."
                    ),
                    "propagation": {
                        "type": ["object", "null"],
                        "description": (
                            "Optional explicit propagation primitive (e.g. prop.ntn_38_811.v1)."
                        ),
                    },
                    "fallback_propagation": {
                        "type": ["object", "null"],
                        "description": "Optional fallback propagation primitive for trace gaps.",
                    },
                },
            },
            "nodes": {
                "type": "array",
                "description": (
                    f"The nodes of the scene, from one to {MAX_COMPOSED_NODES} of them. Each node"
                    " stands where it is placed and mounts one Radio Interface, rf0, with an"
                    " isotropic antenna."
                ),
                "minItems": 1,
                "maxItems": MAX_COMPOSED_NODES,
                "items": node,
            },
            "links": {
                "type": ["array", "null"],
                "description": (
                    "The Logical Links between the nodes, each from src_node_id to dst_node_id,"
                    " each way it is declared. Left out, every terminal is joined to every gateway"
                    " and every two gateways, both ways."
                ),
                "maxItems": MAX_COMPOSED_LINKS,
                "items": _entry(
                    ("src_node_id", "dst_node_id"),
                    {
                        "link_id": _optional(
                            "string", "Names the link; by its position in links where left out."
                        ),
                        "src_node_id": _property("string", "The node the link starts at."),
                        "dst_node_id": _property("string", "The node the link ends at."),
                        "link_role": _optional(
                            "string",
                            "The role the link plays; access where left out.",
                            enum=list(SUPPORTED_LINK_ROLES),
                        ),
                        "src_interface_id": _optional(
                            "string",
                            "The Radio Interface the link starts at; rf0, the one a composed node"
                            " mounts.",
                        ),
                        "dst_interface_id": _optional(
                            "string", "The Radio Interface the link ends at; rf0."
                        ),
                    },
                ),
            },
            "flows": {
                "type": ["array", "null"],
                "description": (
                    "The traffic of the scene, each flow from a node that sends to one that"
                    " receives; a scene carries none where this is left out."
                ),
                "maxItems": MAX_COMPOSED_FLOWS,
                "items": _entry(
                    ("src_node_id", "dst_node_id", "rate_pps", "packet_size_bytes"),
                    {
                        "flow_id": _optional(
                            "string", "Names the flow; by its position in flows where left out."
                        ),
                        "src_node_id": _property(
                            "string", "The node the packets of the flow start from."
                        ),
                        "dst_node_id": _property(
                            "string", "The node the packets of the flow are sent to."
                        ),
                        "rate_pps": _property(
                            "number",
                            "How many packets a second the flow offers.",
                            exclusiveMinimum=0,
                        ),
                        "packet_size_bytes": _property(
                            "integer", "How many bytes one packet of the flow holds.", minimum=1
                        ),
                        "model": _optional(
                            "string",
                            "How the flow offers its packets: cbr, poisson or bursty on_off.",
                            enum=["cbr", "poisson", "on_off"],
                        ),
                        "on_duration_s": _optional(
                            "number",
                            "Mean/fixed ON duration in seconds for on_off flows.",
                            exclusiveMinimum=0,
                        ),
                        "off_duration_s": _optional(
                            "number",
                            "Mean/fixed OFF duration in seconds for on_off flows.",
                            minimum=0,
                        ),
                        "distribution": _optional(
                            "string",
                            "ON/OFF duration distribution.",
                            enum=["exponential", "deterministic"],
                        ),
                        "start_s": _optional(
                            "number",
                            "When the flow starts, in seconds into the run; at the start where"
                            " left out.",
                            minimum=0,
                        ),
                        "end_s": _optional(
                            "number",
                            "When the flow stops, in seconds into the run; at the end of the run"
                            " where left out.",
                            exclusiveMinimum=0,
                        ),
                        "mcs": _optional(
                            "integer",
                            "The modulation and coding scheme of the flow, by its index.",
                            minimum=0,
                            maximum=MAX_COMPOSED_MCS,
                        ),
                    },
                ),
            },
            "jammers": {
                "type": ["array", "null"],
                "description": (
                    "What the jammers emit and when. A jammer emits only while an entry names it."
                ),
                "maxItems": MAX_COMPOSED_JAMMERS,
                "items": _entry(
                    ("node_id",),
                    {
                        "jammer_id": _optional(
                            "string",
                            "Names the jammer; by its position in jammers where left out.",
                        ),
                        "node_id": _property("string", "The node, of role jammer, that emits."),
                        "interface_id": _optional(
                            "string", "The Radio Interface it emits from; rf0."
                        ),
                        "waveform": _optional(
                            "string",
                            "What it emits: barrage, pulsed or ew_profile.",
                            enum=["barrage", "pulsed", "ew_profile"],
                        ),
                        "ew_profile": {
                            "type": ["object", "null"],
                            "description": (
                                "Parameters of interf.ew_profile.v1 when waveform is ew_profile."
                            ),
                        },
                        "pulse_period_s": _optional(
                            "number",
                            "How far apart the pulses are, in seconds; of a pulsed waveform.",
                            exclusiveMinimum=0,
                        ),
                        "duty_cycle": _optional(
                            "number",
                            "The share of each period a pulse fills; of a pulsed waveform.",
                            exclusiveMinimum=0,
                            exclusiveMaximum=1,
                        ),
                        "start_s": _optional(
                            "number",
                            "When it starts emitting, in seconds into the run; at the start where"
                            " left out.",
                            minimum=0,
                        ),
                        "end_s": _optional(
                            "number",
                            "When it stops emitting, in seconds into the run; at the end of the"
                            " run where left out.",
                            exclusiveMinimum=0,
                        ),
                    },
                ),
            },
            "plugins": {
                "type": ["array", "null"],
                "description": (
                    "The Control Policy Plugins bound over the nodes of the scene, each as"
                    " list_plugins names it."
                ),
                "items": _entry(
                    ("plugin_id",),
                    {
                        "instance_id": _optional(
                            "string",
                            "Names the binding in the scene; the plugin's id where left out.",
                        ),
                        "plugin_id": _property(
                            "string", "The Control Policy Plugin that is bound."
                        ),
                        "plugin_version": _optional(
                            "string",
                            "The version of the plugin; the newest this host serves where left"
                            " out.",
                        ),
                        "scope": {
                            "type": ["object", "null"],
                            "description": (
                                "Over which nodes the policy holds authority, by the fields of the"
                                " Control Scope: node_ids, interface_refs, subnet_ids, roles and"
                                " all_nodes. Over every node where left out."
                            ),
                        },
                        "trigger": {
                            "type": ["object", "null"],
                            "description": (
                                "When the policy is asked for a decision, by the fields of the"
                                " Trigger Policy: kind, interval_ms, event_kind and"
                                " min_cooldown_ms. Every 200 ms where left out."
                            ),
                        },
                        "params": {
                            "type": ["object", "null"],
                            "description": (
                                "The parameters of the policy, each as the plugin's own schema"
                                " takes it."
                            ),
                        },
                    },
                ),
            },
        },
    }


def register_compose_tools(server: McpServer) -> None:
    """Register the scenario-composition tool on ``server``.

    The server keeps a copy of the input schema, and the schema is made here for the server being
    registered, so two servers share nothing.
    """
    server.register_tool(
        ToolSpec(
            name="compose_scenario",
            description=(
                "Compose a scene from a declaration, node by node, and answer with it as a Twin"
                " Scene Bundle. spec declares the nodes with their radios, the Logical Links"
                " between them, the traffic, the jammers and the control policies bound over"
                " them: every node stands where the declaration places it and mounts the radio it"
                " describes, with the power it gives as tx_power_dbm. The same declaration, the"
                " same venue and the same base_seed always make the same scene under the same"
                " digest. The scene stands in the Twin Venue named by venue_id with"
                " venue_version, or sent as a document in venue; where neither is given it stands"
                " in a venue made round its nodes. Nothing is stored unless save is true. Then the"
                " scene is saved to the scene library for the signed-in user, and the venue made"
                " round it is stored first where no venue was given; a venue sent as a document"
                " must already be stored, as save_venue stores it. The answer leads with saved,"
                " digest, venue_id and venue_version, and carries the scene in bundle: as the"
                " library holds it once it is saved, and under an id of its own where a different"
                " scene is already stored under the id declared. A scene that changes what belongs"
                " to the venue's Live Site is refused (403 SITE_BOUNDARY_LOCKED), and a venue of"
                " anybody else's is not found. What the declaration gets wrong is refused (400)"
                " with its reason in details. Open a Twin session on the scene with"
                " create_twin_session to run it, or open it in the Web Console with"
                " open_in_viewport. An answer too large for the context budget is cut back to its"
                " start and marked truncated: compose a scene of fewer nodes to read the whole of"
                " it."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "spec": _declaration(),
                    "venue": _property(
                        "object",
                        "The Twin Venue the scene stands in, as a document: as import_venue,"
                        " save_venue or inspect_scene give it. Every node stands inside its"
                        " bounds, each node its Live Site locks is a node of the scene, and its"
                        " routes are those a node may walk. Not stored by this tool.",
                    ),
                    "venue_id": _property(
                        "string",
                        "The id of a stored Twin Venue the scene stands in; give venue_version"
                        " with it, and not venue.",
                    ),
                    "venue_version": _property(
                        "string",
                        "The version of the Twin Venue the scene stands in, as inspect_scene names"
                        " it; give venue_id with it.",
                    ),
                    "base_seed": _property(
                        "integer",
                        "The seed of the random streams of a run of the scene.",
                        minimum=0,
                        maximum=_MAX_INT64,
                        default=_DEFAULT_SEED,
                    ),
                    "save": _property(
                        "boolean",
                        "Save the scene to the scene library, and the venue made round it where no"
                        " venue was given.",
                        default=False,
                    ),
                },
                "required": ["spec"],
            },
            handler=_compose_scenario,
        )
    )
