"""A ``Twin Scene Bundle`` composed from what the caller declares, node by node.

:func:`compose_scenario` builds any scene the Python engine runs from one declarative mapping: the
nodes with their radios, the ``Logical Link`` s between them, the traffic, the jammers and the
``Control Policy Plugin`` s bound over them. Where
:func:`~wsim.scene_builders.scene_assembler.assemble_scene` lays a venue out after one of three
templates, the composer lays nothing out and invents nothing. Every node stands where the caller
places it and mounts the radio the caller describes, so a scene that no template was written for
can be built all the same.

Nothing is read from disk or from the network, no clock is consulted and no random number is
drawn. The same declaration, the same venue and the same seed always make the same scene under the
same digest, and the declaration and the venue are never changed.

The declaration
---------------

``compose_scenario`` takes one mapping with these keys. A key whose value is null is read as left
out.

``scenario_id`` names the scene and the scenario in it. ``duration_s`` is how long it runs: above
zero and up to an hour. ``title``, ``description`` and ``version`` are optional: the title names the
bundle and is the scenario id when left out, the description says nothing when left out, and the
version is the scenario's own, ``1.0.0`` when left out.

``environment`` is optional. ``path_loss_exponent`` is the exponent of ``prop.log_distance.v1``,
from 1 to 6 and 3 when left out. ``noise_figure_db`` (5) and ``ambient_psd_dbm_hz`` (-174) are the
environment's own. ``reference_distance_m`` and ``reference_loss_db`` are the propagation model's
and are left to the engine when left out.

``nodes`` is the one key that must be given. It holds from one to :data:`MAX_COMPOSED_NODES`
entries, and each says what one node is:

* ``node_id`` names the node, and no two nodes share an id.
* ``role`` is ``gateway``, ``terminal``, ``jammer`` or ``passive_monitor``. A ``relay`` and a
  ``satellite`` are refused: a relay has no place among the links a scene makes for itself, and a
  satellite needs a constellation, which a declaration does not carry.
* ``position_m`` is ``[x, y, z]`` in metres, each within a thousand million of the origin. In a
  venue every node stands inside its ``bounds_m``.
* ``center_freq_hz``, ``bandwidth_hz`` and ``tx_power_dbm`` describe the one ``Radio Interface``
  a node mounts, ``rf0``, which has an isotropic antenna. The band lies above zero hertz and the
  power within a thousand decibels of one milliwatt, where no ratio of powers runs out of range.
* ``mac`` is ``tdma`` (when left out), ``ul_grant``, ``csma`` or ``prb_ofdma``, written as the
  name alone or as a mapping of a ``mode`` and the parameters the primitive's schema declares
  (``{"mode": "csma", "contention_window_slots": 31}``). ``total_prbs``, ``ul_scheduler`` and
  ``slot_offset_s`` may be written as keys of the node instead, for the two MACs that take them.
* ``route_id`` names a route of the venue, and the node then walks it by ``mob.waypoints.v1``
  from where it stands: the corners of the route are written as offsets from its position, and
  it keeps the height it was given. ``speed_mps`` is how fast, and is the route's own speed when
  left out. A corner the node stands on already is no corner to reach. Without a venue there is
  no route to name.
* ``terminal_type`` says what kind of node it is, and ``metadata`` carries any other labels, as
  text by text.

A node may give ``noise_figure_db``: the noise figure is the environment's alone, so every node
that gives it must give the same one, which becomes the environment's; where
``environment.noise_figure_db`` is given too, the two must agree. Two keys are refused by name,
``tx_gain_db`` and
``rx_gain_db``: a ``Radio Interface`` has one antenna, which serves to transmit and to receive, and
a composed node mounts an isotropic one.

Every node says what it is in ``metadata["terminal_type"]``. A gateway is a ``base_station``, a
jammer a ``jammer`` and a passive monitor a ``passive_monitor``. A terminal that stands still is
``fixed``; one that walks a route is a ``vehicle`` where the route is taken at more than 3 m/s and
a ``pedestrian`` otherwise. A ``terminal_type`` the caller gives is written in place of these.
The keys ``terminal_type``, ``route_id`` and ``speed_mps`` are the composer's to write in
``metadata``, and a node may not give them there.

The MACs
--------

A node that mounts ``mac.tdma.v1`` is given a frame with a slot for every node that mounts it, ten
slots at least, and no slot is shorter than a millisecond or than the longest packet of the scene
is on the air, so that no transmission runs on into the slot of another node. A node may give the
frame's ``frame_duration_s`` and ``slots_per_frame`` itself, the two together.

A gateway that mounts ``mac.ul_grant.v1`` divides each slot of one millisecond into 50 ``Physical
Resource Blocks`` and grants the uplinks of its terminals, and its own packets, in turn (``rr``),
or by proportional fairness when ``ul_scheduler`` says ``pf``. A terminal that mounts it sends
only with a grant and names nothing of its own. The gateways share the band, so every gateway
after the first starts its slot grid at its own share of a slot unless the caller gives
``slot_offset_s``. A node that mounts ``mac.prb_ofdma.v1`` schedules its own queue from a slot of
the same length and blocks, by proportional fairness unless its ``ul_scheduler`` says ``rr`` or
``priority``.

A jammer mounts ``mac.tx_only.v1`` and no other MAC: it transmits and never receives. It emits
only while an entry of ``jammers`` names it, between ``start_s`` and ``end_s``, with the waveform
``barrage`` or ``pulsed``.

The links, the traffic and the policies
---------------------------------------

``links`` is optional. Left out, every terminal is joined to every gateway by two ``Logical Link``
s of role ``access``, one each way, and every two gateways by two of role ``relay``, one each way,
with no ``RELAY`` node between them. A jammer and a passive monitor are joined to nothing, and a
scene that holds a terminal and no gateway is refused: nothing would be joined to the terminal.
Given,
only the links it declares are made, each from ``src_node_id`` to ``dst_node_id``, each way it is
declared, on ``rf0`` (the one interface a composed node mounts: another is refused), with the role
``access`` unless it names another of the four roles of the ground.

``flows`` is optional, and a scene without one carries no traffic. Each flow goes from
``src_node_id`` to ``dst_node_id`` at ``rate_pps`` packets a second, of ``packet_size_bytes``, by
``traffic.cbr.v1`` or by ``traffic.poisson.v1`` where ``model`` says ``poisson``, from ``start_s``
(0) to ``end_s`` (the end of the run), at ``mcs`` (0), which may be at most
:data:`MAX_COMPOSED_MCS`.

``plugins`` is optional. Each entry binds one ``Control Policy Plugin`` the host serves, by
``plugin_id`` and, where more than one version is served, by ``plugin_version``, as the instance
``instance_id`` (the plugin's id when left out). The ``scope`` and the ``trigger`` are written as
the contract's own fields; left out, the scope is every node and the trigger asks for a decision
every 200 ms, as the scene assembler binds the handover policy. ``params`` is checked against the
plugin's schema. The compiler then judges the binding as it judges any other:
a policy without a stage, a trigger that names a raw per-packet callback, two policies that write
one ``Control Knob`` on one target, or one that reads a ``Control Blackboard`` topic nothing
writes, is refused.

How deep a declaration may nest
-------------------------------

A declaration nests mappings and lists at most :data:`MAX_DECLARATION_DEPTH` deep, counting
itself. Nothing a scene declares lies more than about eight deep: a parameter is a number, a text
or a short list. A tree nested deeper is refused as the declaration is read, before anything
copies it or measures it against a schema, since either would run out of stack on it.

The venue
---------

With a ``venue``, the scene is bound to that version of it by its digest, every node stands
inside its bounds, and each node its ``Live Site`` locks is a node of the scene. Without one, the
scene stands in a venue made for it alone: one named after the scene, that is a box round every
node with a margin of a tenth of its longest side, at least a metre, on every side.
:func:`bounding_venue` gives that venue again for a scene composed without one, so that it can be
saved in a store before the scene that names it.

Every refusal is a :class:`~wsim.contracts.SchemaValidationError`, which answers 400, and names a
``reason`` in its ``details``, with the section, the entry and the field it concerns:

* what could not be read at all: ``invalid_spec`` (no mapping, or a section that is no list of
  mappings), ``not_utf8`` (a string that cannot be written as UTF-8, such as a lone surrogate),
  ``not_finite_number`` (a NaN or an infinity, wherever it lies) and ``invalid_venue``;
* a key or a field: ``unknown_key``, ``missing_field``, ``invalid_text``, ``invalid_number`` (a
  ``bool``, a NaN or a string given as a number among them), ``invalid_choice``,
  ``unsupported_field`` and ``reserved_metadata_key``;
* a count, a depth or an id: ``too_many_nodes``, ``too_many_links``, ``too_many_flows``,
  ``too_many_jammers``, ``max_depth_exceeded`` and ``duplicate_id``;
* a reference to what the scene does not hold: ``dangling_node_id``, ``dangling_route_id``,
  ``unknown_interface_id``, ``locked_node_missing`` and ``node_out_of_bounds``;
* what a node is: ``unknown_role``, ``unsupported_role``, ``speed_without_route``,
  ``unknown_mac_mode``, ``invalid_mac_param`` and ``invalid_mac_for_role``;
* what joins, carries or emits: ``invalid_link`` (one that joins a node to itself or to a jammer,
  or is declared twice over), ``invalid_flow`` (one that starts where nothing sends, or at the node
  it ends at), ``invalid_jammer`` (one on a node that is no jammer, or a second on one radio) and
  ``invalid_window``;
* a bound policy: ``unknown_plugin``, ``unsupported_plugin_kind``, ``invalid_plugin_params``,
  ``invalid_trigger``, ``single_writer_conflict`` and ``capability_mismatch``;
* what the contracts or the compiler refused once the scene was assembled, which names the cause:
  ``invalid_scene``; and ``locked_node_id_blank``, where the venue's ``Live Site`` locks a node by
  an id that is blank, and ``engine_unavailable``, on a host the Python engine does not name.

The seed given as ``base_seed`` is refused as ``invalid_seed`` unless it is a whole number from
zero up to what a 64-bit integer holds. No refusal is longer than a thousand characters: a schema
quotes the value it refuses, and a value may be as long as the caller likes.

An overflow or a recursion that happens under the composer, for whatever is declared, is refused
like the rest, as ``invalid_spec``, and names what was raised.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from numbers import Integral, Real
from typing import Any, Literal

from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from wsim.compiler import compile_scenario, validate_against_schema
from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    PluginKind,
    PluginManifest,
    RadioInterfaceSpec,
    ScenarioSpec,
    SchemaValidationError,
    TrafficFlowSpec,
    TriggerPolicy,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueRoute,
    sha256_canonical,
)
from wsim.contracts.enums import TriggerKind, VenueKind
from wsim.contracts.errors import (
    CapabilityMismatchError,
    ResourceNotFoundError,
    SingleWriterConflictError,
    TriggerPolicyViolationError,
    WsimError,
)
from wsim.contracts.models import EngineCapabilityManifest, GroundOrigin, OrbitSlot
from wsim.engine_ref import reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig

MacMode = Literal["tdma", "ul_grant", "csma", "prb_ofdma"]

SUPPORTED_MAC_MODES: tuple[MacMode, ...] = ("tdma", "ul_grant", "csma", "prb_ofdma")
#: The roles a composed node has, as a declaration writes them.
SUPPORTED_ROLES: tuple[str, ...] = (
    "gateway",
    "terminal",
    "relay",
    "satellite",
    "jammer",
    "passive_monitor",
)
#: The roles of a ``Logical Link`` on the ground, as a declaration writes them.
SUPPORTED_LINK_ROLES: tuple[str, ...] = ("access", "relay", "backup", "backbone")

MAX_COMPOSED_NODES = 1024
MAX_COMPOSED_LINKS = 16384
MAX_COMPOSED_FLOWS = 512
MAX_COMPOSED_JAMMERS = 64

#: The longest a composed scene runs, in seconds.
MAX_DURATION_S = 3600.0
#: The most ``Physical Resource Blocks`` a slot of a composed scene is divided into.
MAX_TOTAL_PRBS = 275
#: The highest modulation and coding scheme a flow of a composed scene may name, by index. The
#: engine doubles the payload rate with every index, and an index in the hundreds of millions is
#: no rate at all: it overflows, and one in the billions is computed for minutes. At 31 the rate
#: is two thousand million times the base rate: the engine still runs a scene at it, and the
#: reference policies choose among the first five.
MAX_COMPOSED_MCS = 31
#: How many mappings and lists a declaration may nest one inside another, counting the declaration
#: itself. Nothing a scene declares lies more than about eight deep, and a tree nested hundreds
#: deep is no parameter: it cannot even be copied without the copy running out of stack.
MAX_DECLARATION_DEPTH = 32

#: The only version of an ``Engine Primitive`` the Python engine implements.
_PRIMITIVE_VERSION = "1.0.0"
#: The one ``Radio Interface`` a composed node mounts.
_INTERFACE_ID = "rf0"
#: A TDMA frame has ten slots at least.
_FRAME_SLOTS = 10
#: The slot of the two MACs that schedule blocks of it, and the blocks it is divided into.
_SLOT_S = 0.001
_TOTAL_PRBS = 50
#: The speed a route is taken at, in metres a second, above which a terminal on it is a
#: ``vehicle``; at it and below, a ``pedestrian``.
_VEHICLE_ABOVE_MPS = 3.0
#: The roles a link may not be given outside a constellation, and why.
_SATELLITE_LINK_ROLES = ("service", "feeder", "inter_satellite")
#: The keys the composer writes in a node's ``metadata`` itself.
_RESERVED_METADATA_KEYS = ("terminal_type", "route_id", "speed_mps")
#: The keys of a node that the contracts cannot carry, and where each of them lives instead.
_UNSUPPORTED_NODE_KEYS = {
    "tx_gain_db": "a Radio Interface has one antenna, which serves to transmit and to receive,"
    " and a composed node mounts an isotropic one",
    "rx_gain_db": "a Radio Interface has one antenna, which serves to transmit and to receive,"
    " and a composed node mounts an isotropic one",
}
#: What a whole number of a declaration may be at most: what a 64-bit integer holds.
_MAX_INT64 = (1 << 63) - 1
#: How far from the origin a node may stand, in metres, so that a venue can be boxed round it.
_MAX_COORDINATE_M = 1.0e9
#: How far a transmit power may lie from zero, in dBm. A power is turned into a ratio of powers
#: before the engine uses it, and a ratio of ten to the thousand is as far as that goes.
_MAX_POWER_DBM = 1000.0
#: The most packets a second a flow may offer: beyond a packet a nanosecond nothing is simulated.
_MAX_RATE_PPS = 1.0e9
#: The default MCS of a composed flow: the most robust one, as the scenes assembled for the twin.
#: How often a bound policy is asked to decide where the caller says neither how nor when, as
#: often as the scene assembler asks the handover policy.
_DECISION_MS = 200.0
_DEFAULT_MCS = 0

_TOP_KEYS = (
    "scenario_id",
    "duration_s",
    "environment",
    "nodes",
    "links",
    "flows",
    "jammers",
    "plugins",
    "title",
    "description",
    "version",
    "deduplicate_profiles",
    "constellation_ref",
    "ground_origin",
)
_ENVIRONMENT_KEYS = (
    "path_loss_exponent",
    "reference_distance_m",
    "reference_loss_db",
    "noise_figure_db",
    "ambient_psd_dbm_hz",
    "propagation",
    "fallback_propagation",
)
_NODE_KEYS = (
    "node_id",
    "role",
    "position_m",
    "terminal_type",
    "route_id",
    "speed_mps",
    "mobility",
    "mac",
    "antenna",
    "propagation",
    "interfaces",
    "orbit",
    "center_freq_hz",
    "bandwidth_hz",
    "tx_power_dbm",
    "tx_gain_db",
    "rx_gain_db",
    "noise_figure_db",
    "total_prbs",
    "ul_scheduler",
    "slot_offset_s",
    "metadata",
)
_INTERFACE_KEYS = (
    "interface_id",
    "center_freq_hz",
    "bandwidth_hz",
    "tx_power_dbm",
    "mac",
    "antenna",
    "propagation",
    "noise_figure_db",
    "total_prbs",
    "ul_scheduler",
    "slot_offset_s",
)
_LINK_KEYS = (
    "link_id",
    "src_node_id",
    "dst_node_id",
    "link_role",
    "src_interface_id",
    "dst_interface_id",
)
_FLOW_KEYS = (
    "flow_id",
    "src_node_id",
    "dst_node_id",
    "rate_pps",
    "packet_size_bytes",
    "model",
    "on_duration_s",
    "off_duration_s",
    "distribution",
    "start_s",
    "end_s",
    "mcs",
)
_JAMMER_KEYS = (
    "jammer_id",
    "node_id",
    "interface_id",
    "waveform",
    "pulse_period_s",
    "duty_cycle",
    "ew_profile",
    "start_s",
    "end_s",
)
_PLUGIN_KEYS = ("instance_id", "plugin_id", "plugin_version", "scope", "trigger", "params")

Position = tuple[float, float, float]


# ---------------------------------------------------------------------------
# 1. Reading the declaration
# ---------------------------------------------------------------------------


#: The most characters a refusal is written in. A schema quotes the value it refuses, and a value
#: is as long as the caller likes: the refusal is cut, and does not grow with it.
_MAX_MESSAGE = 1000


def _refused(reason: str, message: str, **details: Any) -> SchemaValidationError:
    """A refusal that answers 400 and whose ``details`` name its ``reason``.

    The message is cut to :data:`_MAX_MESSAGE` characters, so that no refusal quotes a huge value
    whole, or grows with the length of what was declared.
    """
    if len(message) > _MAX_MESSAGE:
        message = message[: _MAX_MESSAGE - 3] + "..."
    return SchemaValidationError(message, details={"reason": reason, **details})


def _shown(value: object) -> str:
    """``value`` as text for a refusal, cut short where it is long.

    A whole number longer than a 64-bit integer is described by its length and not written out:
    one of thousands of digits cannot be written at all. A value that cannot be written out at
    all, as one whose repr raises or a tree of containers the walk does not follow, is named by
    its type: a refusal is written whatever the value it refuses.
    """
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > _MAX_INT64:
        return f"an integer of {value.bit_length()} bits"
    try:
        text = repr(value)
    except Exception:
        return f"a {type(value).__name__}"
    return text if len(text) <= 120 else text[:117] + "..."


@dataclass(frozen=True)
class _At:
    """Where a value lies in a declaration: its section, its entry there and its field."""

    section: str
    field: str = ""
    index: int | None = None

    def __str__(self) -> str:
        place = self.section if self.index is None else f"{self.section}[{self.index}]"
        return f"{place}.{self.field}" if self.field else place

    def details(self) -> dict[str, Any]:
        said: dict[str, Any] = {"section": self.section}
        if self.index is not None:
            said["index"] = self.index
        if self.field:
            said["field"] = self.field
        return said


def _text(value: object, at: _At, *, blank: bool = False) -> str:
    """``value`` as text, which says something unless ``blank`` allows it to be empty."""
    if not isinstance(value, str) or (not blank and not value.strip()):
        wanted = "text" if blank else "text that says something"
        raise _refused(
            "invalid_text", f"{at} must be {wanted}; found {_shown(value)}", **at.details()
        )
    return value


def _number(
    value: object,
    at: _At,
    *,
    above_zero: bool = False,
    at_least: float | None = None,
    at_most: float | None = None,
) -> float:
    """``value`` as a finite number within its bounds, or a refusal.

    A ``bool`` is not a number here, whatever Python's own ``isinstance`` says of it, and neither
    is a whole number too large to be written as a finite one.
    """
    wanted = "a finite number"
    if above_zero:
        wanted = "a finite number above zero"
    elif at_least is not None and at_most is not None:
        wanted = f"a finite number from {at_least:g} to {at_most:g}"
    elif at_least is not None:
        wanted = f"a finite number of at least {at_least:g}"
    elif at_most is not None:
        wanted = f"a finite number of at most {at_most:g}"
    if isinstance(value, bool) or not isinstance(value, Real):
        raise _refused(
            "invalid_number", f"{at} must be {wanted}; found {_shown(value)}", **at.details()
        )
    try:
        number = float(value)
    except OverflowError:
        raise _refused("invalid_number", f"{at} must be {wanted}", **at.details()) from None
    if not math.isfinite(number) or (above_zero and number <= 0.0):
        raise _refused(
            "invalid_number", f"{at} must be {wanted}; found {_shown(value)}", **at.details()
        )
    if (at_least is not None and number < at_least) or (at_most is not None and number > at_most):
        raise _refused(
            "invalid_number", f"{at} must be {wanted}; found {_shown(value)}", **at.details()
        )
    return number


def _whole(
    value: object, at: _At, *, at_least: int | None = None, at_most: int | None = None
) -> int:
    """``value`` as a whole number that is no ``bool`` and fits a 64-bit integer, or a refusal."""
    low = 0 if at_least is None else at_least
    high = _MAX_INT64 if at_most is None else min(at_most, _MAX_INT64)
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise _refused(
            "invalid_number",
            f"{at} must be a whole number from {low} to {high}; found {_shown(value)}",
            **at.details(),
        )
    whole = int(value)
    if not low <= whole <= high:
        raise _refused(
            "invalid_number",
            f"{at} must be a whole number from {low} to {high}; found {_shown(value)}",
            **at.details(),
        )
    return whole


def _choice(value: object, allowed: Sequence[str], at: _At) -> str:
    """``value`` as one of ``allowed``, or a refusal."""
    if not isinstance(value, str) or value not in allowed:
        raise _refused(
            "invalid_choice",
            f"{at} is one of {', '.join(allowed)}; found {_shown(value)}",
            **at.details(),
        )
    return value


def _place(value: object, at: _At) -> Position:
    """``value`` as a point ``[x, y, z]`` in metres, or a refusal."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 3:
        raise _refused(
            "invalid_number",
            f"{at} must be three numbers, [x, y, z]; found {_shown(value)}",
            **at.details(),
        )
    limit = _MAX_COORDINATE_M
    x, y, z = (
        _number(
            axis, _At(at.section, f"{at.field}[{step}]", at.index), at_least=-limit, at_most=limit
        )
        for step, axis in enumerate(value)
    )
    return (x, y, z)


def _fields(entry: Mapping[str, Any], allowed: Sequence[str], at: _At) -> dict[str, Any]:
    """What one entry declares, without the keys it leaves null.

    A key the section does not read is refused, whichever of its kind comes first in alphabetical
    order, and the refusal names the keys the section does take.
    """
    unknown = sorted(key for key in entry if key not in allowed)
    if unknown:
        raise _refused(
            "unknown_key",
            f"{at} names the key {unknown[0]!r}, which it does not take; it takes"
            f" {', '.join(allowed)}",
            **at.details(),
            key=unknown[0],
        )
    return {key: value for key, value in entry.items() if value is not None}


def _given(fields: Mapping[str, Any], name: str, at: _At) -> Any:
    """The value of the key ``name`` of ``fields``, which must have been given."""
    if name not in fields:
        raise _refused("missing_field", f"{at} is left out and must be given", **at.details())
    return fields[name]


def _entries(
    value: object, section: str, limit: int | None = None, too_many: str = ""
) -> list[Mapping[str, Any]]:
    """A section of the declaration as its entries: a list of mappings, and no longer than
    ``limit`` where the section has one."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise _refused(
            "invalid_spec", f"{section} must be a list of mappings; found {_shown(value)}"
        )
    if limit is not None and len(value) > limit:
        raise _refused(
            too_many,
            f"{section} holds at most {limit} entries; {len(value)} were asked for",
            limit=limit,
        )
    for index, entry in enumerate(value):
        if not isinstance(entry, Mapping):
            raise _refused(
                "invalid_spec",
                f"{section}[{index}] must be a mapping; found {_shown(entry)}",
                index=index,
            )
    return value


def _mapping(value: object, at: _At) -> Mapping[str, Any]:
    """``value`` as a mapping, or a refusal."""
    if not isinstance(value, Mapping):
        raise _refused(
            "invalid_spec", f"{at} must be a mapping; found {_shown(value)}", **at.details()
        )
    return value


def _texts(value: object, at: _At) -> list[str]:
    """``value`` as a list of texts that say something, or a refusal."""
    if not isinstance(value, list):
        raise _refused(
            "invalid_spec", f"{at} must be a list; found {_shown(value)}", **at.details()
        )
    return [
        _text(item, _At(at.section, f"{at.field}[{index}]", at.index))
        for index, item in enumerate(value)
    ]


def _walkable(value: object) -> None:
    """Refuse, wherever it lies in ``value``, a string that cannot be written as UTF-8, a number
    that is NaN or infinite or a whole number no 64-bit integer holds, a key that is no text, and
    a tree of mappings and lists nested deeper than :data:`MAX_DECLARATION_DEPTH`.

    The declaration is walked through mappings and lists by a stack of its own, so that a deep tree
    is refused for its depth and is never recursed into: the first copy of it would run the
    composer out of stack. The depth is counted from the declaration down, each container one more
    than the one it lies in, and it is checked before anything else is done with the container. A
    container that holds itself ends the walk where it is seen again.
    """
    pending: list[tuple[object, int]] = [(value, 1)]
    seen: set[int] = set()
    while pending:
        item, depth = pending.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise _refused(
                    "not_utf8", "the declaration holds a string that is not UTF-8 text"
                ) from None
        elif isinstance(item, bool):
            continue
        elif isinstance(item, int):
            if not -_MAX_INT64 <= item <= _MAX_INT64:
                raise _refused(
                    "invalid_number",
                    f"the declaration holds a whole number of {item.bit_length()} bits, and no"
                    f" whole number of it is longer than a 64-bit integer",
                )
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise _refused(
                    "not_finite_number", "the declaration holds a number that is NaN or infinite"
                )
        elif depth > MAX_DECLARATION_DEPTH:
            raise _refused(
                "max_depth_exceeded",
                "the declaration nests mappings and lists more than"
                f" {MAX_DECLARATION_DEPTH} deep, counting itself, and no declaration is nested"
                " deeper",
                limit=MAX_DECLARATION_DEPTH,
            )
        elif isinstance(item, Mapping):
            if id(item) not in seen:
                seen.add(id(item))
                for key in item:
                    if not isinstance(key, str):
                        raise _refused(
                            "invalid_spec",
                            f"a key of the declaration must be text; found {_shown(key)}",
                        )
                pending.extend((child, depth + 1) for child in item)
                pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, (list, tuple)) and id(item) not in seen:
            seen.add(id(item))
            pending.extend((child, depth + 1) for child in item)


@dataclass(frozen=True)
class _Interface:
    interface_id: str
    mode: str
    params: dict[str, Any]
    center_hz: float
    bandwidth_hz: float
    power_dbm: float
    antenna: ModelSpecRef
    noise_figure_db: float | None = None
    propagation: ModelSpecRef | None = None


@dataclass(frozen=True)
class _Node:
    """One node as its entry declares it, read but not yet built."""

    node_id: str
    role: NodeRole
    place: Position
    kind: str | None
    """The ``terminal_type`` the caller gave, or ``None`` to derive it."""
    route: VenueRoute | None
    speed_mps: float | None
    mode: str
    params: dict[str, Any]
    center_hz: float
    bandwidth_hz: float
    power_dbm: float
    noise_figure_db: float | None
    """The noise figure the node gives, or ``None`` where it leaves it to the environment."""
    metadata: dict[str, str]
    interfaces: tuple[_Interface, ...] = ()
    custom_mobility: ModelSpecRef | None = None
    orbit: OrbitSlot | None = None


@dataclass(frozen=True)
class _Link:
    link_id: str
    src_node_id: str
    dst_node_id: str
    src_interface_id: str
    dst_interface_id: str
    role: LinkRole


@dataclass(frozen=True)
class _Flow:
    flow_id: str
    src_node_id: str
    dst_node_id: str
    rate_pps: float
    packet_size_bytes: int
    model_type: str
    model_params: dict[str, Any]
    start_s: float
    stop_s: float
    mcs: int


@dataclass(frozen=True)
class _Jammer:
    jammer_id: str
    node_id: str
    interface_id: str
    pulsed: bool
    pulse_period_s: float | None
    duty_cycle: float | None
    start_s: float
    stop_s: float | None
    ew_params: dict[str, Any] | None = None


#: The keys of a node that stand for a parameter of its MAC, and the parameter each names.
_MAC_SHORTCUTS = {
    "total_prbs": "total_prbs",
    "ul_scheduler": "scheduler",
    "slot_offset_s": "slot_offset_s",
}
#: The roles through which a node grants the uplink of a cell, and so names the slot of its MAC.
_STATION_ROLES = (NodeRole.GATEWAY, NodeRole.RELAY, NodeRole.SATELLITE)
#: What a flow is carried by, as a declaration names it.
_CBR, _POISSON, _ON_OFF = "traffic.cbr.v1", "traffic.poisson.v1", "traffic.on_off.v1"
_FLOW_MODELS = {
    "cbr": _CBR,
    _CBR: _CBR,
    "poisson": _POISSON,
    _POISSON: _POISSON,
    "on_off": _ON_OFF,
    _ON_OFF: _ON_OFF,
}


def _model(primitive: str, **params: Any) -> ModelSpecRef:
    """A reference to an ``Engine Primitive`` of the Python engine, with its parameters."""
    return ModelSpecRef(type=primitive, version=_PRIMITIVE_VERSION, params=params)


def _capability() -> EngineCapabilityManifest:
    """The ``Engine Capability Manifest`` of the Python engine, which says what a scene mounts."""
    try:
        return reference_capability_manifest()
    except ValueError as error:  # a host whose architecture the engine does not name
        raise _refused(
            "engine_unavailable", f"the Python engine names no architecture for this host: {error}"
        ) from None


def _mac_schema(manifest: EngineCapabilityManifest, mode: str) -> dict[str, Any]:
    """The schema of the parameters of ``mac.{mode}.v1``, as the engine declares it."""
    primitive_id = f"mac.{mode}.v1"
    declared = {item.primitive_id: item for item in manifest.primitives}
    return declared[primitive_id].params_json_schema


def _registry() -> dict[tuple[str, str], PluginManifest]:
    """The plugins the host serves, by ``(plugin_id, version)``, as the platform registers them.

    They are built in memory from the manifests of the official reference plugins; nothing is
    read for them.
    """
    from plugins_examples import official_manifests

    return official_manifests()


def _role(
    value: object,
    index: int,
    *,
    has_explicit_links: bool = False,
    has_constellation: bool = False,
) -> NodeRole:
    """``role`` of one node as a role a composed node can have, or a refusal."""
    at = _At("nodes", "role", index)
    if isinstance(value, str):
        if value == "relay" and not has_explicit_links:
            raise _refused(
                "unsupported_role",
                f"{at} cannot be 'relay': a relay has no place among the links a scene makes for"
                " itself; declare links explicitly",
                **at.details(),
            )
        if value == "satellite" and not has_constellation:
            raise _refused(
                "unsupported_role",
                f"{at} cannot be 'satellite': a satellite needs a constellation, which this"
                " declaration does not carry",
                **at.details(),
            )
        if value in SUPPORTED_ROLES:
            return NodeRole(value)
    raise _refused(
        "unknown_role",
        f"{at} is one of {', '.join(SUPPORTED_ROLES)}; found {_shown(value)}",
        **at.details(),
    )


def _metadata(value: object, index: int) -> dict[str, str]:
    """The labels a node is given besides the ones the composer writes, as text by text."""
    if value is None:
        return {}
    at = _At("nodes", "metadata", index)
    given = _mapping(value, at)
    for key in sorted(given):
        if key in _RESERVED_METADATA_KEYS:
            raise _refused(
                "reserved_metadata_key",
                f"{at} cannot hold {key!r}: the composer writes it itself, from the node's role,"
                " its route and its speed, or from the node's own terminal_type",
                **at.details(),
                key=key,
            )
    written: dict[str, str] = {}
    for key in sorted(given):
        name = _text(key, at)
        written[name] = _text(given[key], _At("nodes", f"metadata[{key!r}]", index))
    return written


def _walk_of(
    fields: Mapping[str, Any], venue: TwinVenue | None, index: int
) -> tuple[VenueRoute | None, float | None]:
    """The route a node walks and how fast, from ``route_id`` and ``speed_mps``."""
    at = _At("nodes", "route_id", index)
    if "route_id" not in fields:
        if "speed_mps" in fields:
            raise _refused(
                "speed_without_route",
                f"nodes[{index}] gives speed_mps without a route to walk: a node that stands"
                " still has no speed",
                **_At("nodes", "speed_mps", index).details(),
            )
        return None, None
    route_id = _text(fields["route_id"], at)
    if venue is None:
        raise _refused(
            "dangling_route_id",
            f"{at} names route {route_id!r}, but the scene is composed without a venue and so"
            " has no route to walk",
            **at.details(),
            route_id=route_id,
        )
    route = next((item for item in venue.routes if item.route_id == route_id), None)
    if route is None:
        raise _refused(
            "dangling_route_id",
            f"{at} names route {route_id!r}, which the venue does not hold; it holds"
            f" {', '.join(item.route_id for item in venue.routes)}",
            **at.details(),
            route_id=route_id,
        )
    speed = route.default_speed_mps
    if "speed_mps" in fields:
        speed = _number(fields["speed_mps"], _At("nodes", "speed_mps", index), above_zero=True)
    return route, speed


def _mac(
    fields: Mapping[str, Any], index: int, role: NodeRole, manifest: EngineCapabilityManifest
) -> tuple[str, dict[str, Any]]:
    """The MAC a node mounts, as its mode and the parameters the caller gave for it."""
    at = _At("nodes", "mac", index)
    declared = fields.get("mac")
    if role is NodeRole.JAMMER:
        named = ["mac"] * (declared is not None)
        named += [key for key in _MAC_SHORTCUTS if key in fields]
        if named:
            raise _refused(
                "invalid_mac_for_role",
                f"nodes[{index}] is a jammer, which mounts mac.tx_only.v1 alone and so takes none"
                f" of {', '.join(named)}",
                **at.details(),
            )
        return "tx_only", {}
    mode: object
    params: dict[str, Any] = {}
    if declared is None:
        mode = "tdma"
    elif isinstance(declared, str):
        mode = declared
    elif isinstance(declared, Mapping):
        mode = declared.get("mode")
        # A copy, and a deep one: a list the caller gives, of transmit slots say, is not the
        # scene's to share with the caller.
        params = copy.deepcopy(
            {key: value for key, value in declared.items() if key != "mode" and value is not None}
        )
    else:
        mode = None
    if not isinstance(mode, str) or mode not in SUPPORTED_MAC_MODES:
        raise _refused(
            "unknown_mac_mode",
            f"{at} names one of {', '.join(SUPPORTED_MAC_MODES)}, the MACs a composed node"
            f" mounts; {_shown(declared)} is none of them",
            **at.details(),
        )
    schema = _mac_schema(manifest, mode)
    properties: dict[str, Any] = schema["properties"]
    for key, parameter in _MAC_SHORTCUTS.items():
        if key not in fields:
            continue
        key_at = _At("nodes", key, index)
        if parameter in params:
            raise _refused(
                "invalid_mac_param",
                f"{key_at} gives {parameter!r} twice, as a key of the node and in mac; give it"
                " once",
                **key_at.details(),
            )
        if parameter not in properties:
            raise _refused(
                "invalid_mac_param",
                f"{key_at} cannot be given: mac.{mode}.v1 takes no {parameter!r}",
                **key_at.details(),
            )
        if parameter == "scheduler":
            params[parameter] = _choice(fields[key], properties[parameter]["enum"], key_at)
        elif parameter == "total_prbs":
            params[parameter] = _whole(fields[key], key_at, at_least=1, at_most=MAX_TOTAL_PRBS)
        else:
            params[parameter] = _number(fields[key], key_at, at_least=0.0)
    if mode == "ul_grant" and role not in _STATION_ROLES:
        # A terminal that waits for the grants of a station names nothing of its own.
        named = sorted(set(params) - {"max_tx_attempts"})
        if named:
            raise _refused(
                "invalid_mac_param",
                f"nodes[{index}] is no gateway, so its mac.ul_grant.v1 names nothing of its own;"
                f" it takes none of {', '.join(named)}",
                **at.details(),
            )
    frame_keys = {"frame_duration_s", "slots_per_frame"}
    if mode == "tdma" and len(frame_keys & params.keys()) == 1:
        raise _refused(
            "invalid_mac_param",
            f"{at} names one of frame_duration_s and slots_per_frame alone: name the frame's"
            " length and its slot count together, or neither",
            **at.details(),
        )
    try:
        validate_against_schema(params, schema, subject=f"the mac of nodes[{index}]")
    except SchemaValidationError as error:
        raise _refused("invalid_mac_param", error.message, **at.details()) from None
    if "total_prbs" in params:
        _whole(params["total_prbs"], at, at_least=1, at_most=MAX_TOTAL_PRBS)
    if "slot_offset_s" in params:
        slot_s = params.get("slot_duration_s", _SLOT_S)
        if not 0.0 <= params["slot_offset_s"] < slot_s:
            raise _refused(
                "invalid_mac_param",
                f"{_At('nodes', 'slot_offset_s', index)} must lie inside the slot it offsets,"
                f" which is {slot_s} s long",
                **_At("nodes", "slot_offset_s", index).details(),
            )
    return mode, params


def _antenna_spec(raw: object, at: _At, manifest: EngineCapabilityManifest) -> ModelSpecRef:
    if raw is None:
        return _model("ant.isotropic.v1")
    if isinstance(raw, str):
        prim = {"isotropic": "ant.isotropic.v1", "directional": "ant.directional.v1"}.get(raw, raw)
        params: dict[str, Any] = {}
    else:
        mapped = _mapping(raw, at)
        raw_type = _text(
            mapped.get("type", "directional"), _At(at.section, f"{at.field}.type", at.index)
        )
        prim = {"isotropic": "ant.isotropic.v1", "directional": "ant.directional.v1"}.get(
            raw_type, raw_type
        )
        raw_params = mapped.get("params")
        if raw_params is not None:
            params = copy.deepcopy(
                dict(_mapping(raw_params, _At(at.section, f"{at.field}.params", at.index)))
            )
        else:
            params = copy.deepcopy(
                {k: v for k, v in mapped.items() if k != "type" and v is not None}
            )
    declared = {item.primitive_id: item for item in manifest.primitives}
    if prim not in declared or declared[prim].category.value != "antenna":
        raise _refused("invalid_choice", f"{at} names unknown antenna {prim!r}", **at.details())
    try:
        validate_against_schema(params, declared[prim].params_json_schema, subject=str(at))
    except SchemaValidationError as exc:
        raise _refused("invalid_spec", exc.message, **at.details()) from None
    return ModelSpecRef(type=prim, version=_PRIMITIVE_VERSION, params=params)


def _propagation_spec(raw: object, at: _At, manifest: EngineCapabilityManifest) -> ModelSpecRef:
    mapped = _mapping(raw, at)
    raw_type = _text(_given(mapped, "type", at), _At(at.section, f"{at.field}.type", at.index))
    aliases = {
        "log_distance": "prop.log_distance.v1",
        "free_space": "prop.free_space.v1",
        "doppler_fast_fading": "prop.doppler_fast_fading.v1",
        "ntn_38_811": "prop.ntn_38_811.v1",
        "ntn_rain": "prop.ntn_rain.v1",
        "terrain_dem": "prop.terrain_dem.v1",
        "passthrough": "prop.passthrough.v1",
    }
    prim = aliases.get(raw_type, raw_type)
    raw_params = mapped.get("params")
    if raw_params is not None:
        params = copy.deepcopy(
            dict(_mapping(raw_params, _At(at.section, f"{at.field}.params", at.index)))
        )
    else:
        params = copy.deepcopy({k: v for k, v in mapped.items() if k != "type" and v is not None})
    declared = {item.primitive_id: item for item in manifest.primitives}
    if prim not in declared or declared[prim].category.value != "channel":
        raise _refused(
            "invalid_choice", f"{at} names unknown propagation model {prim!r}", **at.details()
        )
    try:
        validate_against_schema(params, declared[prim].params_json_schema, subject=str(at))
    except SchemaValidationError as exc:
        raise _refused("invalid_spec", exc.message, **at.details()) from None
    return ModelSpecRef(type=prim, version=_PRIMITIVE_VERSION, params=params)


def _mobility_spec(raw: object, at: _At, manifest: EngineCapabilityManifest) -> ModelSpecRef:
    mapped = _mapping(raw, at)
    raw_type = _text(_given(mapped, "type", at), _At(at.section, f"{at.field}.type", at.index))
    aliases = {
        "static": "mob.static.v1",
        "linear": "mob.linear.v1",
        "waypoints": "mob.waypoints.v1",
        "random_waypoint": "mob.random_waypoint.v1",
        "trajectory_trace": "mob.trajectory_trace.v1",
        "orbit": "mob.orbit.v1",
    }
    prim = aliases.get(raw_type, raw_type)
    raw_params = mapped.get("params")
    if raw_params is not None:
        params = copy.deepcopy(
            dict(_mapping(raw_params, _At(at.section, f"{at.field}.params", at.index)))
        )
    else:
        params = copy.deepcopy({k: v for k, v in mapped.items() if k != "type" and v is not None})
    declared = {item.primitive_id: item for item in manifest.primitives}
    if prim not in declared or declared[prim].category.value != "mobility":
        raise _refused(
            "invalid_choice", f"{at} names unknown mobility model {prim!r}", **at.details()
        )
    try:
        validate_against_schema(params, declared[prim].params_json_schema, subject=str(at))
    except SchemaValidationError as exc:
        raise _refused("invalid_spec", exc.message, **at.details()) from None
    return ModelSpecRef(type=prim, version=_PRIMITIVE_VERSION, params=params)


def _node(
    entry: Mapping[str, Any],
    index: int,
    venue: TwinVenue | None,
    manifest: EngineCapabilityManifest,
    *,
    has_explicit_links: bool = False,
    has_constellation: bool = False,
) -> _Node:
    """One entry of ``nodes`` as a node, standing inside the venue where there is one."""
    at = _At("nodes", "", index)
    fields = _fields(entry, _NODE_KEYS, at)
    for key in sorted(_UNSUPPORTED_NODE_KEYS):
        if key in fields:
            key_at = _At("nodes", key, index)
            raise _refused(
                "unsupported_field",
                f"{key_at} cannot be given: {_UNSUPPORTED_NODE_KEYS[key]}",
                **key_at.details(),
            )
    node_id = _text(_given(fields, "node_id", at), _At("nodes", "node_id", index))
    role = _role(
        _given(fields, "role", at),
        index,
        has_explicit_links=has_explicit_links,
        has_constellation=has_constellation,
    )
    if role is NodeRole.SATELLITE and "position_m" not in fields:
        place: Position = (0.0, 0.0, 0.0)
    else:
        place = _place(_given(fields, "position_m", at), _At("nodes", "position_m", index))
    if role is not NodeRole.SATELLITE and venue is not None and not _inside(place, venue.bounds_m):
        place_at = _At("nodes", "position_m", index)
        raise _refused(
            "node_out_of_bounds",
            f"{place_at} of node {node_id!r} lies outside the bounds of the venue,"
            f" {list(venue.bounds_m)}",
            **place_at.details(),
            node_id=node_id,
            position_m=list(place),
            bounds_m=list(venue.bounds_m),
        )
    orbit: OrbitSlot | None = None
    if "orbit" in fields:
        orbit_at = _At("nodes", "orbit", index)
        orbit_map = _fields(
            _mapping(fields["orbit"], orbit_at),
            ("shell_id", "plane_index", "satellite_index"),
            orbit_at,
        )
        orbit = OrbitSlot(
            shell_id=_text(
                _given(orbit_map, "shell_id", orbit_at),
                _At("nodes", "orbit.shell_id", index),
            ),
            plane_index=_whole(
                _given(orbit_map, "plane_index", orbit_at),
                _At("nodes", "orbit.plane_index", index),
                at_least=0,
            ),
            satellite_index=_whole(
                _given(orbit_map, "satellite_index", orbit_at),
                _At("nodes", "orbit.satellite_index", index),
                at_least=0,
            ),
        )
    elif role is NodeRole.SATELLITE:
        raise _refused(
            "missing_field",
            f"nodes[{index}].orbit is left out and must be given for a satellite node",
            **_At("nodes", "orbit", index).details(),
        )
    kind = None
    if "terminal_type" in fields:
        kind = _text(fields["terminal_type"], _At("nodes", "terminal_type", index))
    route, speed = _walk_of(fields, venue, index)
    custom_mobility: ModelSpecRef | None = None
    if "mobility" in fields:
        custom_mobility = _mobility_spec(
            fields["mobility"], _At("nodes", "mobility", index), manifest
        )
    elif role is NodeRole.SATELLITE:
        custom_mobility = _model("mob.orbit.v1")

    default_antenna = _antenna_spec(fields.get("antenna"), _At("nodes", "antenna", index), manifest)
    default_prop = (
        _propagation_spec(fields["propagation"], _At("nodes", "propagation", index), manifest)
        if "propagation" in fields
        else None
    )

    built_interfaces: list[_Interface] = []
    if "interfaces" in fields:
        raw_ifaces = _entries(fields["interfaces"], f"nodes[{index}].interfaces")
        if not raw_ifaces:
            raise _refused(
                "missing_field",
                f"nodes[{index}].interfaces holds no interface; a node mounts at least one",
                **_At("nodes", "interfaces", index).details(),
            )
        seen_if_ids: set[str] = set()
        for if_idx, raw_if in enumerate(raw_ifaces):
            if_at = _At("nodes", f"interfaces[{if_idx}]", index)
            if_fields = _fields(raw_if, _INTERFACE_KEYS, if_at)
            if_id = _text(
                if_fields.get("interface_id", f"rf{if_idx}"),
                _At("nodes", f"interfaces[{if_idx}].interface_id", index),
            )
            if if_id in seen_if_ids:
                raise _refused(
                    "duplicate_id",
                    f"two interfaces share id {if_id!r} on node {node_id!r}",
                    **if_at.details(),
                )
            seen_if_ids.add(if_id)
            merged_mac_fields = dict(if_fields)
            if "mac" not in merged_mac_fields and "mac" in fields:
                merged_mac_fields["mac"] = fields["mac"]
            if_mode, if_params = _mac(merged_mac_fields, index, role, manifest)
            if_center = _number(
                if_fields["center_freq_hz"]
                if "center_freq_hz" in if_fields
                else _given(fields, "center_freq_hz", if_at),
                _At("nodes", f"interfaces[{if_idx}].center_freq_hz", index),
                above_zero=True,
            )
            if_bw = _number(
                if_fields["bandwidth_hz"]
                if "bandwidth_hz" in if_fields
                else _given(fields, "bandwidth_hz", if_at),
                _At("nodes", f"interfaces[{if_idx}].bandwidth_hz", index),
                above_zero=True,
            )
            if if_bw >= 2.0 * if_center:
                raise _refused(
                    "invalid_number",
                    f"{if_at}.bandwidth_hz must leave the band above zero hertz",
                    **if_at.details(),
                )
            if_pwr = _number(
                if_fields["tx_power_dbm"]
                if "tx_power_dbm" in if_fields
                else _given(fields, "tx_power_dbm", if_at),
                _At("nodes", f"interfaces[{if_idx}].tx_power_dbm", index),
                at_least=-_MAX_POWER_DBM,
                at_most=_MAX_POWER_DBM,
            )
            if_ant = (
                _antenna_spec(
                    if_fields["antenna"],
                    _At("nodes", f"interfaces[{if_idx}].antenna", index),
                    manifest,
                )
                if "antenna" in if_fields
                else default_antenna
            )
            if_prop = (
                _propagation_spec(
                    if_fields["propagation"],
                    _At("nodes", f"interfaces[{if_idx}].propagation", index),
                    manifest,
                )
                if "propagation" in if_fields
                else default_prop
            )
            if_nf = _optional_number(if_fields, "noise_figure_db", if_at, above_zero=False)
            built_interfaces.append(
                _Interface(
                    interface_id=if_id,
                    mode=if_mode,
                    params=if_params,
                    center_hz=if_center,
                    bandwidth_hz=if_bw,
                    power_dbm=if_pwr,
                    antenna=if_ant,
                    noise_figure_db=if_nf,
                    propagation=if_prop,
                )
            )
        first_if = built_interfaces[0]
        return _Node(
            node_id=node_id,
            role=role,
            place=place,
            kind=kind,
            route=route,
            speed_mps=speed,
            mode=first_if.mode,
            params=first_if.params,
            center_hz=first_if.center_hz,
            bandwidth_hz=first_if.bandwidth_hz,
            power_dbm=first_if.power_dbm,
            noise_figure_db=_optional_number(fields, "noise_figure_db", at, above_zero=False),
            metadata=_metadata(fields.get("metadata"), index),
            interfaces=tuple(built_interfaces),
            custom_mobility=custom_mobility,
            orbit=orbit,
        )

    mode, params = _mac(fields, index, role, manifest)
    center_hz = _number(
        _given(fields, "center_freq_hz", at), _At("nodes", "center_freq_hz", index), above_zero=True
    )
    bandwidth_hz = _number(
        _given(fields, "bandwidth_hz", at), _At("nodes", "bandwidth_hz", index), above_zero=True
    )
    if bandwidth_hz >= 2.0 * center_hz:
        band_at = _At("nodes", "bandwidth_hz", index)
        raise _refused(
            "invalid_number",
            f"{band_at} must leave the band of node {node_id!r} above zero hertz: it is centred"
            f" at {center_hz:g} Hz",
            **band_at.details(),
        )
    power_dbm = _number(
        _given(fields, "tx_power_dbm", at),
        _At("nodes", "tx_power_dbm", index),
        at_least=-_MAX_POWER_DBM,
        at_most=_MAX_POWER_DBM,
    )
    single_if = _Interface(
        interface_id=_INTERFACE_ID,
        mode=mode,
        params=params,
        center_hz=center_hz,
        bandwidth_hz=bandwidth_hz,
        power_dbm=power_dbm,
        antenna=default_antenna,
        noise_figure_db=None,
        propagation=default_prop,
    )
    return _Node(
        node_id=node_id,
        role=role,
        place=place,
        kind=kind,
        route=route,
        speed_mps=speed,
        mode=mode,
        params=params,
        center_hz=center_hz,
        bandwidth_hz=bandwidth_hz,
        power_dbm=power_dbm,
        noise_figure_db=_optional_number(fields, "noise_figure_db", at, above_zero=False),
        metadata=_metadata(fields.get("metadata"), index),
        interfaces=(single_if,),
        custom_mobility=custom_mobility,
        orbit=orbit,
    )


def _inside(place: Position, bounds_m: Sequence[float]) -> bool:
    """Whether each coordinate of ``place`` lies between the bounds of its axis."""
    return all(
        bounds_m[2 * axis] <= coordinate <= bounds_m[2 * axis + 1]
        for axis, coordinate in enumerate(place)
    )


def _node_named(value: object, at: _At, nodes: Mapping[str, _Node]) -> str:
    """A node id that names a node the scene holds."""
    node_id = _text(value, at)
    if node_id not in nodes:
        raise _refused(
            "dangling_node_id",
            f"{at} names node {node_id!r}, which the scene does not hold",
            **at.details(),
            node_id=node_id,
        )
    return node_id


def _interface_named(value: object, at: _At, node: _Node | None = None) -> str:
    """An interface id that names a ``Radio Interface`` the node mounts."""
    interface_id = _text(value, at)
    mounted = (
        tuple(iface.interface_id for iface in node.interfaces)
        if node is not None and node.interfaces
        else (_INTERFACE_ID,)
    )
    if interface_id not in mounted:
        raise _refused(
            "unknown_interface_id",
            f"{at} names Radio Interface {interface_id!r}; node mounts {', '.join(mounted)}",
            **at.details(),
            interface_id=interface_id,
        )
    return interface_id


def _link(
    entry: Mapping[str, Any],
    index: int,
    nodes: Mapping[str, _Node],
    *,
    has_constellation: bool = False,
) -> _Link:
    """One entry of ``links`` as a link between two nodes the scene holds."""
    at = _At("links", "", index)
    fields = _fields(entry, _LINK_KEYS, at)
    src = _node_named(_given(fields, "src_node_id", at), _At("links", "src_node_id", index), nodes)
    dst = _node_named(_given(fields, "dst_node_id", at), _At("links", "dst_node_id", index), nodes)
    role_at = _At("links", "link_role", index)
    role = fields.get("link_role", "access")
    if not has_constellation and isinstance(role, str) and role in _SATELLITE_LINK_ROLES:
        raise _refused(
            "invalid_choice",
            f"{role_at} names the role of a link that joins a satellite, and a composed scene has"
            f" none: it is one of {', '.join(SUPPORTED_LINK_ROLES)}",
            **role_at.details(),
        )
    allowed_roles = (
        (*SUPPORTED_LINK_ROLES, *_SATELLITE_LINK_ROLES)
        if has_constellation
        else SUPPORTED_LINK_ROLES
    )
    role = LinkRole(_choice(role, allowed_roles, role_at))
    ends = (
        nodes[src].role,
        nodes[dst].role,
    )
    if src == dst or NodeRole.JAMMER in ends:
        why = "joins a node to itself" if src == dst else "has a jammer at one of its ends"
        raise _refused(
            "invalid_link",
            f"links[{index}] {why}: a link joins two different nodes, and a jammer carries no"
            " packets",
            **at.details(),
        )
    default_src_if = (
        nodes[src].interfaces[0].interface_id if nodes[src].interfaces else _INTERFACE_ID
    )
    default_dst_if = (
        nodes[dst].interfaces[0].interface_id if nodes[dst].interfaces else _INTERFACE_ID
    )
    return _Link(
        link_id=_text(fields.get("link_id", f"link-{index}"), _At("links", "link_id", index)),
        src_node_id=src,
        dst_node_id=dst,
        src_interface_id=_interface_named(
            fields.get("src_interface_id", default_src_if),
            _At("links", "src_interface_id", index),
            nodes[src],
        ),
        dst_interface_id=_interface_named(
            fields.get("dst_interface_id", default_dst_if),
            _At("links", "dst_interface_id", index),
            nodes[dst],
        ),
        role=role,
    )


def _automatic(nodes: Sequence[_Node]) -> list[_Link]:
    """The links a scene makes for itself when the caller declares none.

    Every terminal is joined to every gateway by two links of role ``access``, one each way, and
    every two gateways by two of role ``relay``, one each way. The ids count the terminals and
    the gateways, so that no two ids meet whatever the nodes are called.
    """
    gateways = [node.node_id for node in nodes if node.role is NodeRole.GATEWAY]
    terminals = [node.node_id for node in nodes if node.role is NodeRole.TERMINAL]
    both = (_INTERFACE_ID, _INTERFACE_ID)
    return [
        *(
            _Link(f"up-{device}-{station}", terminal, gateway, *both, LinkRole.ACCESS)
            for device, terminal in enumerate(terminals)
            for station, gateway in enumerate(gateways)
        ),
        *(
            _Link(f"down-{station}-{device}", gateway, terminal, *both, LinkRole.ACCESS)
            for device, terminal in enumerate(terminals)
            for station, gateway in enumerate(gateways)
        ),
        *(
            _Link(
                f"peer-{first}-{second}", gateways[first], gateways[second], *both, LinkRole.RELAY
            )
            for first in range(len(gateways))
            for second in range(len(gateways))
            if first != second
        ),
    ]


def _flow(
    entry: Mapping[str, Any], index: int, nodes: Mapping[str, _Node], duration_s: float
) -> _Flow:
    """One entry of ``flows`` as traffic between two nodes the scene holds."""
    at = _At("flows", "", index)
    fields = _fields(entry, _FLOW_KEYS, at)
    src = _node_named(_given(fields, "src_node_id", at), _At("flows", "src_node_id", index), nodes)
    dst = _node_named(_given(fields, "dst_node_id", at), _At("flows", "dst_node_id", index), nodes)
    ends = (nodes[src].role, nodes[dst].role)
    if src == dst or ends[0] not in _CARRYING_ROLES or NodeRole.JAMMER in ends:
        why = "starts and ends at the same node" if src == dst else None
        if why is None:
            why = (
                "starts at a node that sends nothing"
                if ends[0] not in _CARRYING_ROLES
                else "has a jammer at one of its ends"
            )
        raise _refused(
            "invalid_flow",
            f"flows[{index}] {why}: a flow goes from a node that sends to a node that receives",
            **at.details(),
        )
    rate_at = _At("flows", "rate_pps", index)
    rate_pps = _number(_given(fields, "rate_pps", at), rate_at, above_zero=True)
    if rate_pps > _MAX_RATE_PPS:
        raise _refused(
            "invalid_number", f"{rate_at} must be of at most {_MAX_RATE_PPS:g}", **rate_at.details()
        )
    start_s = _number(fields.get("start_s", 0.0), _At("flows", "start_s", index), at_least=0.0)
    stop_s = _number(fields.get("end_s", duration_s), _At("flows", "end_s", index), above_zero=True)
    if not start_s < stop_s <= duration_s:
        raise _refused(
            "invalid_window",
            f"flows[{index}] runs from {start_s:g} s to {stop_s:g} s: it must start before it"
            f" stops and stop before the scene ends, at {duration_s:g} s",
            **at.details(),
            start_s=start_s,
            end_s=stop_s,
        )
    model_at = _At("flows", "model", index)
    model = fields.get("model", "cbr")
    if not isinstance(model, str) or model not in _FLOW_MODELS:
        raise _refused(
            "invalid_choice",
            f"{model_at} is one of cbr, poisson, on_off; found {_shown(model)}",
            **model_at.details(),
        )
    resolved_model = _FLOW_MODELS[model]
    model_params: dict[str, Any] = {"rate_pps": rate_pps}
    if resolved_model == _ON_OFF:
        if "on_duration_s" in fields:
            model_params["on_duration_s"] = _number(
                fields["on_duration_s"], _At("flows", "on_duration_s", index), above_zero=True
            )
        if "off_duration_s" in fields:
            model_params["off_duration_s"] = _number(
                fields["off_duration_s"], _At("flows", "off_duration_s", index), at_least=0.0
            )
        if "distribution" in fields:
            model_params["distribution"] = _choice(
                fields["distribution"],
                ("exponential", "deterministic"),
                _At("flows", "distribution", index),
            )
    elif any(k in fields for k in ("on_duration_s", "off_duration_s", "distribution")):
        raise _refused(
            "invalid_flow",
            f"flows[{index}] gives on_off parameters on a {resolved_model} flow",
            **at.details(),
        )
    return _Flow(
        flow_id=_text(fields.get("flow_id", f"flow-{index}"), _At("flows", "flow_id", index)),
        src_node_id=src,
        dst_node_id=dst,
        rate_pps=rate_pps,
        packet_size_bytes=_whole(
            _given(fields, "packet_size_bytes", at),
            _At("flows", "packet_size_bytes", index),
            at_least=1,
        ),
        model_type=resolved_model,
        model_params=model_params,
        start_s=start_s,
        stop_s=stop_s,
        mcs=_whole(
            fields.get("mcs", _DEFAULT_MCS),
            _At("flows", "mcs", index),
            at_least=0,
            at_most=MAX_COMPOSED_MCS,
        ),
    )


def _jammer(
    entry: Mapping[str, Any], index: int, nodes: Mapping[str, _Node], duration_s: float
) -> _Jammer:
    """One entry of ``jammers`` as the emission of a node of role ``jammer`` over a window."""
    at = _At("jammers", "", index)
    fields = _fields(entry, _JAMMER_KEYS, at)
    node_id = _node_named(_given(fields, "node_id", at), _At("jammers", "node_id", index), nodes)
    if nodes[node_id].role is not NodeRole.JAMMER:
        node_at = _At("jammers", "node_id", index)
        raise _refused(
            "invalid_jammer",
            f"{node_at} names node {node_id!r}, which is a {nodes[node_id].role.value} and not a"
            " jammer",
            **node_at.details(),
            node_id=node_id,
        )
    waveform_at = _At("jammers", "waveform", index)
    waveform = fields.get("waveform", "barrage")
    if not isinstance(waveform, str) or waveform not in ("barrage", "pulsed", "ew_profile"):
        raise _refused(
            "invalid_choice",
            f"{waveform_at} is one of barrage, pulsed, ew_profile; found {_shown(waveform)}",
            **waveform_at.details(),
        )
    period_at = _At("jammers", "pulse_period_s", index)
    duty_at = _At("jammers", "duty_cycle", index)
    period = duty = None
    ew_params: dict[str, Any] | None = None
    if waveform == "pulsed":
        period = _number(_given(fields, "pulse_period_s", at), period_at, above_zero=True)
        duty = _number(_given(fields, "duty_cycle", at), duty_at)
        if not 0.0 < duty < 1.0:
            raise _refused(
                "invalid_number",
                f"{duty_at} is above zero and below one; found {duty!r}",
                **duty_at.details(),
            )
    elif waveform == "ew_profile":
        ew_at = _At("jammers", "ew_profile", index)
        ew_params = copy.deepcopy(dict(_mapping(_given(fields, "ew_profile", at), ew_at)))
        ew_schema = {p.primitive_id: p for p in _capability().primitives}[
            "interf.ew_profile.v1"
        ].params_json_schema
        try:
            validate_against_schema(ew_params, ew_schema, subject=str(ew_at))
        except SchemaValidationError as exc:
            raise _refused("invalid_jammer", exc.message, **ew_at.details()) from None
    elif "pulse_period_s" in fields or "duty_cycle" in fields or "ew_profile" in fields:
        named = [key for key in ("pulse_period_s", "duty_cycle", "ew_profile") if key in fields]
        raise _refused(
            "invalid_jammer",
            f"jammers[{index}] emits a barrage waveform, which takes none of"
            f" {', '.join(named)}: only a pulsed waveform has a period and a duty cycle",
            **at.details(),
        )
    start_s = _number(fields.get("start_s", 0.0), _At("jammers", "start_s", index), at_least=0.0)
    stop_s = None
    if "end_s" in fields:
        stop_s = _number(fields["end_s"], _At("jammers", "end_s", index), above_zero=True)
        if not start_s < stop_s <= duration_s:
            raise _refused(
                "invalid_window",
                f"jammers[{index}] emits from {start_s:g} s to {stop_s:g} s: it must start before"
                f" it stops and stop before the scene ends, at {duration_s:g} s",
                **at.details(),
                start_s=start_s,
                end_s=stop_s,
            )
    default_if = (
        nodes[node_id].interfaces[0].interface_id if nodes[node_id].interfaces else _INTERFACE_ID
    )
    return _Jammer(
        jammer_id=_text(
            fields.get("jammer_id", f"jammer-{index}"), _At("jammers", "jammer_id", index)
        ),
        node_id=node_id,
        interface_id=_interface_named(
            fields.get("interface_id", default_if),
            _At("jammers", "interface_id", index),
            nodes[node_id],
        ),
        pulsed=waveform == "pulsed",
        pulse_period_s=period,
        duty_cycle=duty,
        start_s=start_s,
        stop_s=stop_s,
        ew_params=ew_params,
    )


def _newest_first(versions: Iterable[str]) -> list[str]:
    """``versions`` newest first; one that is not a version stands after those that are."""
    parsed: list[tuple[str, Version]] = []
    plain: list[str] = []
    for version in versions:
        try:
            parsed.append((version, Version(version)))
        except InvalidVersion:
            plain.append(version)
    parsed.sort(key=lambda item: item[1], reverse=True)
    return [version for version, _ in parsed] + sorted(plain, reverse=True)


def _scope(value: object, at: _At, nodes: Mapping[str, _Node]) -> ControlScope:
    """The ``Control Scope`` of a bound policy, as the contract's own fields."""
    fields = _fields(_mapping(value, at), _SCOPE_KEYS, at)
    names_at = _At(at.section, f"{at.field}.node_ids", at.index)
    named = [
        _node_named(item, _At(at.section, f"{at.field}.node_ids[{step}]", at.index), nodes)
        for step, item in enumerate(_texts(fields.get("node_ids", []), names_at))
    ]
    given = fields.get("interface_refs", [])
    if not isinstance(given, list):
        raise _refused("invalid_spec", f"{at}.interface_refs must be a list; found {_shown(given)}")
    refs: list[InterfaceTargetRef] = []
    for step, item in enumerate(given):
        ref_at = _At(at.section, f"{at.field}.interface_refs[{step}]", at.index)
        ref = _fields(_mapping(item, ref_at), ("node_id", "interface_id"), ref_at)
        ref_node_id = _node_named(_given(ref, "node_id", ref_at), ref_at, nodes)
        refs.append(
            InterfaceTargetRef(
                node_id=ref_node_id,
                interface_id=_interface_named(
                    _given(ref, "interface_id", ref_at), ref_at, nodes[ref_node_id]
                ),
            )
        )
    roles_at = _At(at.section, f"{at.field}.roles", at.index)
    roles = [
        NodeRole(
            _choice(
                item,
                [role.value for role in NodeRole],
                _At(at.section, f"{at.field}.roles[{step}]", at.index),
            )
        )
        for step, item in enumerate(_texts(fields.get("roles", []), roles_at))
    ]
    if "all_nodes" in fields and not isinstance(fields["all_nodes"], bool):
        flag_at = _At(at.section, f"{at.field}.all_nodes", at.index)
        raise _refused(
            "invalid_choice",
            f"{flag_at} is true or false; found {_shown(fields['all_nodes'])}",
            **flag_at.details(),
        )
    subnets_at = _At(at.section, f"{at.field}.subnet_ids", at.index)
    return ControlScope(
        node_ids=tuple(named),
        interface_refs=tuple(refs),
        subnet_ids=tuple(_texts(fields.get("subnet_ids", []), subnets_at)),
        roles=tuple(roles),
        all_nodes=fields.get("all_nodes", False) is True,
    )


def _trigger(value: object, at: _At) -> TriggerPolicy:
    """The ``TriggerPolicy`` of a bound policy, as the contract's own fields.

    Only the shape is read here: whether the kind and what it names make a decision point the
    compiler judges, as it judges every binding.
    """
    fields = _fields(_mapping(value, at), _TRIGGER_KEYS, at)
    kind = _choice(
        _given(fields, "kind", at),
        tuple(kind.value for kind in TriggerKind),
        _At(at.section, f"{at.field}.kind", at.index),
    )
    interval_ms = _optional_number(fields, "interval_ms", at)
    event_kind = None
    if "event_kind" in fields:
        event_kind = _text(
            fields["event_kind"], _At(at.section, f"{at.field}.event_kind", at.index)
        )
    return TriggerPolicy(
        kind=TriggerKind(kind),
        interval_ms=interval_ms,
        event_kind=event_kind,
        min_cooldown_ms=_optional_number(fields, "min_cooldown_ms", at),
    )


def _optional_number(
    fields: Mapping[str, Any], name: str, at: _At, *, above_zero: bool = True
) -> float | None:
    """A number, above zero unless told otherwise, that the entry may leave out."""
    if name not in fields:
        return None
    where = _At(at.section, f"{at.field}.{name}", at.index) if at.field else _At(at.section, name)
    return _number(fields[name], where, above_zero=above_zero)


@dataclass(frozen=True)
class _Read:
    """All a declaration says once every value of it is read and checked."""

    scenario_id: str
    duration_s: float
    version: str
    environment: _Environment
    nodes: list[_Node]
    links: list[_Link]
    flows: list[_Flow]
    jammers: list[_Jammer]
    policies: list[_Policy]
    deduplicate_profiles: bool = False
    constellation_ref: str | None = None
    ground_origin: GroundOrigin | None = None


@dataclass(frozen=True)
class _Policy:
    """One entry of ``plugins`` as a binding of a control policy the host serves."""

    instance_id: str
    manifest: PluginManifest
    scope: ControlScope
    trigger: TriggerPolicy
    params: dict[str, Any]


def _plugin(
    entry: Mapping[str, Any],
    index: int,
    nodes: Mapping[str, _Node],
    registry: Mapping[tuple[str, str], PluginManifest],
) -> _Policy:
    """One entry of ``plugins``, bound to the manifest of the plugin it names."""
    at = _At("plugins", "", index)
    fields = _fields(entry, _PLUGIN_KEYS, at)
    plugin_id = _text(_given(fields, "plugin_id", at), _At("plugins", "plugin_id", index))
    served = _newest_first(version for named, version in registry if named == plugin_id)
    if not served:
        policies = sorted(
            {key.plugin_id for key in registry.values() if key.kind is PluginKind.CONTROL_POLICY}
        )
        raise _refused(
            "unknown_plugin",
            f"{_At('plugins', 'plugin_id', index)} names plugin {plugin_id!r}, which this host"
            f" does not serve; it serves {', '.join(policies)}",
            **at.details(),
            plugin_id=plugin_id,
        )
    version = served[0]
    if "plugin_version" in fields:
        version = _text(fields["plugin_version"], _At("plugins", "plugin_version", index))
        if version not in served:
            raise _refused(
                "unknown_plugin",
                f"{_At('plugins', 'plugin_version', index)} names version {version!r} of plugin"
                f" {plugin_id!r}; this host serves {', '.join(served)} of it",
                **at.details(),
                plugin_id=plugin_id,
                offered_versions=served,
            )
    manifest = registry[(plugin_id, version)]
    if manifest.kind is not PluginKind.CONTROL_POLICY:
        raise _refused(
            "unsupported_plugin_kind",
            f"{_At('plugins', 'plugin_id', index)} names plugin {plugin_id!r}, which is of the"
            f" kind {manifest.kind.value} and not a control policy: a scene binds control policies"
            " alone",
            **at.details(),
            plugin_id=plugin_id,
            kind=manifest.kind.value,
        )
    instance_id = _text(fields.get("instance_id", plugin_id), _At("plugins", "instance_id", index))
    # Left out, a policy is bound as the scene assembler binds the handover policy: over every
    # node, and asked for a decision every 200 ms.
    scope = ControlScope(all_nodes=True)
    if "scope" in fields:
        scope = _scope(fields["scope"], _At("plugins", "scope", index), nodes)
    trigger = TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=_DECISION_MS)
    if "trigger" in fields:
        trigger = _trigger(fields["trigger"], _At("plugins", "trigger", index))
    params_at = _At("plugins", "params", index)
    params = copy.deepcopy(dict(_mapping(fields.get("params", {}), params_at)))
    try:
        validate_against_schema(
            params, manifest.config_schema, subject=f"the params of plugin binding '{instance_id}'"
        )
    except SchemaValidationError as error:
        raise _refused("invalid_plugin_params", error.message, **params_at.details()) from None
    return _Policy(instance_id, manifest, scope, trigger, params)


@dataclass(frozen=True)
class _Environment:
    """The environment of a scene: what its propagation model and its noise are."""

    exponent: float
    reference_distance_m: float | None
    reference_loss_db: float | None
    noise_figure_db: float
    ambient_psd_dbm_hz: float
    propagation: ModelSpecRef | None = None
    fallback_propagation: ModelSpecRef | None = None


#: The environment of a scene that says nothing of it: the contracts' own values.
_OWN_ENVIRONMENT = _Environment(3.0, None, None, 5.0, -174.0)


def _environment_of(
    fields: Mapping[str, Any],
    declared: Sequence[_Node],
    manifest: EngineCapabilityManifest,
) -> _Environment:
    """The environment of the scene, with the noise figure the nodes give where they give one.

    The noise figure is the environment's alone: every node that gives it must give the same one,
    and it must agree with the one the environment is given, where it is given one.
    """
    environment = _environment(fields.get("environment"), manifest)
    given = fields.get("environment")
    figures = {node.noise_figure_db for node in declared if node.noise_figure_db is not None}
    if len(figures) > 1:
        raise _refused(
            "invalid_number",
            "the noise figure is the environment's alone, and the nodes give more than one:"
            f" {', '.join(f'{figure:g}' for figure in sorted(figures))}",
            section="nodes",
            field="noise_figure_db",
        )
    if figures:
        figure = figures.pop()
        said = isinstance(given, Mapping) and "noise_figure_db" in given
        if said and environment.noise_figure_db != figure:
            raise _refused(
                "invalid_number",
                f"nodes give the noise figure {figure:g} and the environment"
                f" {environment.noise_figure_db:g}: the noise figure is the environment's alone,"
                " and the two must agree",
                section="environment",
                field="noise_figure_db",
            )
        environment = replace(environment, noise_figure_db=figure)
    return environment


def _environment(value: object, manifest: EngineCapabilityManifest) -> _Environment:
    """``environment`` as the exponent, the reference distance and loss, the noise figure and the
    ambient noise, each the contracts' own when left out."""
    at = _At("environment")
    if value is None:
        return _OWN_ENVIRONMENT
    fields = _fields(_mapping(value, at), _ENVIRONMENT_KEYS, at)
    own = _OWN_ENVIRONMENT
    prop = (
        _propagation_spec(fields["propagation"], _At("environment", "propagation"), manifest)
        if "propagation" in fields
        else None
    )
    fallback_prop = (
        _propagation_spec(
            fields["fallback_propagation"], _At("environment", "fallback_propagation"), manifest
        )
        if "fallback_propagation" in fields
        else None
    )
    return _Environment(
        exponent=_number(
            fields.get("path_loss_exponent", own.exponent),
            _At("environment", "path_loss_exponent"),
            at_least=1.0,
            at_most=6.0,
        ),
        reference_distance_m=_optional_number(fields, "reference_distance_m", at),
        reference_loss_db=_optional_number(fields, "reference_loss_db", at, above_zero=False),
        noise_figure_db=_number(
            fields.get("noise_figure_db", own.noise_figure_db),
            _At("environment", "noise_figure_db"),
        ),
        ambient_psd_dbm_hz=_number(
            fields.get("ambient_psd_dbm_hz", own.ambient_psd_dbm_hz),
            _At("environment", "ambient_psd_dbm_hz"),
        ),
        propagation=prop,
        fallback_propagation=fallback_prop,
    )


# ---------------------------------------------------------------------------
# 2. The scene
# ---------------------------------------------------------------------------


def _terminal_type(node: _Node) -> str:
    """What kind of node a node is: what the caller called it, or what it does."""
    if node.kind is not None:
        return node.kind
    if node.route is not None and node.role is NodeRole.TERMINAL:
        speed = node.speed_mps if node.speed_mps is not None else node.route.default_speed_mps
        return "vehicle" if speed > _VEHICLE_ABOVE_MPS else "pedestrian"
    of_role = {
        NodeRole.GATEWAY: "base_station",
        NodeRole.TERMINAL: "fixed",
        NodeRole.RELAY: "relay",
        NodeRole.SATELLITE: "satellite",
        NodeRole.JAMMER: "jammer",
        NodeRole.PASSIVE_MONITOR: "passive_monitor",
    }
    return of_role[node.role]


def _waypoints(node: _Node, bounds_m: Sequence[float] | None) -> list[list[float]]:
    """The route a node walks as ``mob.waypoints.v1`` takes it: offsets from where the node
    stands, the place itself first.

    Flat ground routes preserve the node's starting height; 3D routes with varying Z preserve
    relative altitude deltas clamped within the venue's Z bounds. Where no corner is left to
    reach, the place is written twice over and the node stays where it is.
    """
    route = node.route
    assert route is not None  # a node with no route mounts the mobility of a still node
    route_start_z = route.waypoints_m[0][2]
    is_3d = any(corner[2] != route_start_z for corner in route.waypoints_m)
    corners: list[list[float]] = []
    for x, y, z in route.waypoints_m:
        if bounds_m is not None:
            x = min(max(x, bounds_m[0]), bounds_m[1])
            y = min(max(y, bounds_m[2]), bounds_m[3])
            if is_3d:
                z = min(max(z, bounds_m[4]), bounds_m[5])
        dz = (z - route_start_z) if is_3d else 0.0
        corners.append([x - node.place[0], y - node.place[1], dz])
    # A corner the node stands on already is no corner to reach: it would only be a leg of no
    # length at the start of the route.
    while corners and corners[0] == [0.0, 0.0, 0.0]:
        del corners[0]
    return [[0.0, 0.0, 0.0], *(corners or [[0.0, 0.0, 0.0]])]


def _airtime_s(packet_size_bytes: int, mcs: int) -> float:
    """How long one packet is on the air, as the engine computes it."""
    return PhyConfig().airtime_s(packet_size_bytes, mcs)


def _tdma_frames_by_band(
    declared: Sequence[_Node], slot_ms: int
) -> dict[tuple[str, str], tuple[float, int]]:
    """Compute per-band TDMA frame sizes across overlapping TDMA Radio Interfaces."""
    tdma_ifaces: list[tuple[tuple[str, str], float, float]] = []
    for node in declared:
        for iface in node.interfaces:
            if iface.mode == "tdma":
                low = iface.center_hz - 0.5 * iface.bandwidth_hz
                high = iface.center_hz + 0.5 * iface.bandwidth_hz
                tdma_ifaces.append(((node.node_id, iface.interface_id), low, high))
    if not tdma_ifaces:
        return {}
    n = len(tdma_ifaces)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        _, low_i, high_i = tdma_ifaces[i]
        for j in range(i + 1, n):
            _, low_j, high_j = tdma_ifaces[j]
            if min(high_i, high_j) > max(low_i, low_j):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    comp_counts: dict[int, int] = {}
    for i in range(n):
        root = find(i)
        comp_counts[root] = comp_counts.get(root, 0) + 1
    frames: dict[tuple[str, str], tuple[float, int]] = {}
    for i, (key, _, _) in enumerate(tdma_ifaces):
        slots = max(_FRAME_SLOTS, comp_counts[find(i)])
        frames[key] = (slots * slot_ms / 1000.0, slots)
    return frames


def _mac_of_interface(
    role: NodeRole,
    iface: _Interface,
    station: int,
    stations: int,
    frame: tuple[float, int],
) -> ModelSpecRef:
    params = dict(iface.params)
    if iface.mode == "tdma":
        params = {"frame_duration_s": frame[0], "slots_per_frame": frame[1], **params}
    elif iface.mode == "prb_ofdma":
        params = {
            "slot_duration_s": _SLOT_S,
            "total_prbs": _TOTAL_PRBS,
            "scheduler": "pf",
            **params,
        }
    elif iface.mode == "ul_grant" and role in _STATION_ROLES:
        slot_s = params.get("slot_duration_s", _SLOT_S)
        params = {
            "slot_duration_s": _SLOT_S,
            "slot_offset_s": station * slot_s / max(stations, 1),
            "total_prbs": _TOTAL_PRBS,
            "scheduler": "rr",
            **params,
        }
    return ModelSpecRef(type=f"mac.{iface.mode}.v1", version=_PRIMITIVE_VERSION, params=params)


def _scene(read: _Read, venue: TwinVenue | None, seed: int) -> ScenarioSpec:
    """The scenario of the declaration: what was read, built into the contracts' models."""
    declared, links, flows, jammers, policies = (
        read.nodes,
        read.links,
        read.flows,
        read.jammers,
        read.policies,
    )
    _one_id_each("links", [link.link_id for link in links])
    _one_id_each(
        "links",
        [
            f"{link.src_node_id}/{link.src_interface_id} to {link.dst_node_id}/"
            f"{link.dst_interface_id} as {link.role.value}"
            for link in links
        ],
        reason="invalid_link",
        twice_over="two links join the same two Radio Interfaces with the same role",
    )
    _one_id_each("flows", [flow.flow_id for flow in flows])
    _one_id_each("jammers", [jammer.jammer_id for jammer in jammers])
    _one_id_each("plugins", [policy.instance_id for policy in policies])
    _one_id_each(
        "jammers",
        [f"{jammer.node_id}/{jammer.interface_id}" for jammer in jammers],
        reason="invalid_jammer",
        twice_over="two jammers emit from the one Radio Interface",
    )

    # -- the frame of the nodes that share each band by TDMA
    slot_ms = _slot_ms(flows)
    default_frame = (_FRAME_SLOTS * slot_ms / 1000.0, _FRAME_SLOTS)
    band_frames = _tdma_frames_by_band(declared, slot_ms)
    granting = [
        node
        for node in declared
        if any(iface.mode == "ul_grant" for iface in node.interfaces)
        and node.role in _STATION_ROLES
    ]

    # -- profiles and nodes (deduplicated when requested)
    profiles: dict[str, NodeProfile] = {}
    profile_by_digest: dict[str, str] = {}
    nodes: dict[str, HeterogeneousNodeSpec] = {}
    for node in declared:
        metadata = {"terminal_type": _terminal_type(node), **node.metadata}
        mobility = (
            node.custom_mobility if node.custom_mobility is not None else _model("mob.static.v1")
        )
        if node.route is not None:
            speed = node.speed_mps if node.speed_mps is not None else node.route.default_speed_mps
            mobility = _model(
                "mob.waypoints.v1",
                waypoints_m=_waypoints(node, None if venue is None else venue.bounds_m),
                speed_mps=speed,
                closed_loop=node.route.closed_loop,
            )
            metadata = {**metadata, "route_id": node.route.route_id, "speed_mps": str(speed)}
        station = next(
            (step for step, other in enumerate(granting) if other.node_id == node.node_id), 0
        )
        iface_specs = tuple(
            RadioInterfaceSpec(
                interface_id=iface.interface_id,
                band_center_hz=iface.center_hz,
                bandwidth_hz=iface.bandwidth_hz,
                tx_power_dbm=iface.power_dbm,
                antenna=iface.antenna,
                protocol_stack=_mac_of_interface(
                    node.role,
                    iface,
                    station,
                    len(granting),
                    band_frames.get((node.node_id, iface.interface_id), default_frame),
                ),
                noise_figure_db=iface.noise_figure_db,
                propagation=iface.propagation,
            )
            for iface in node.interfaces
        )
        candidate_profile = NodeProfile(
            profile_id=node.node_id,
            role=node.role,
            mobility=mobility,
            interfaces=iface_specs,
        )
        profile_id = node.node_id
        if read.deduplicate_profiles:
            sig = sha256_canonical(
                {
                    "role": candidate_profile.role.value,
                    "mobility": candidate_profile.mobility.model_dump(mode="json"),
                    "interfaces": [i.model_dump(mode="json") for i in candidate_profile.interfaces],
                }
            )
            existing = profile_by_digest.get(sig)
            if existing is not None:
                profile_id = existing
            else:
                profile_by_digest[sig] = profile_id
                profiles[profile_id] = candidate_profile
        else:
            profiles[profile_id] = candidate_profile
        nodes[node.node_id] = HeterogeneousNodeSpec(
            node_id=node.node_id,
            profile_id=profile_id,
            position_m=node.place,
            metadata=metadata,
            orbit=node.orbit,
        )

    # -- the environment, the links, the traffic, the jammers and the policies
    environment = read.environment
    reference: dict[str, Any] = {}
    if environment.reference_distance_m is not None:
        reference["reference_distance_m"] = environment.reference_distance_m
    if environment.reference_loss_db is not None:
        reference["reference_loss_db"] = environment.reference_loss_db
    env_prop = (
        environment.propagation
        if environment.propagation is not None
        else _model("prop.log_distance.v1", exponent=environment.exponent, **reference)
    )
    return ScenarioSpec(
        scenario_id=read.scenario_id,
        version=read.version,
        duration_s=read.duration_s,
        constellation_ref=read.constellation_ref,
        ground_origin=read.ground_origin,
        environment=EnvironmentSpec(
            propagation=env_prop,
            fallback_propagation=environment.fallback_propagation,
            noise_figure_db=environment.noise_figure_db,
            ambient_psd_dbm_hz=environment.ambient_psd_dbm_hz,
        ),
        node_profiles=profiles,
        nodes=nodes,
        logical_links={
            link.link_id: LogicalLinkSpec(
                link_id=link.link_id,
                src_node_id=link.src_node_id,
                src_interface_id=link.src_interface_id,
                dst_node_id=link.dst_node_id,
                dst_interface_id=link.dst_interface_id,
                link_role=link.role,
            )
            for link in links
        },
        traffic_flows={
            flow.flow_id: TrafficFlowSpec(
                flow_id=flow.flow_id,
                src_node_id=flow.src_node_id,
                dst_node_id=flow.dst_node_id,
                model=_model(flow.model_type, **flow.model_params),
                start_s=flow.start_s,
                stop_s=flow.stop_s,
                packet_size_bytes=flow.packet_size_bytes,
                mcs=flow.mcs,
            )
            for flow in flows
        },
        jammers={
            jammer.jammer_id: JammerSpec(
                jammer_id=jammer.jammer_id,
                node_id=jammer.node_id,
                interface_id=jammer.interface_id,
                waveform=_waveform_of(jammer),
                start_s=jammer.start_s,
                stop_s=jammer.stop_s,
            )
            for jammer in jammers
        },
        plugin_bindings={
            policy.instance_id: PluginBinding(
                instance_id=policy.instance_id,
                plugin_id=policy.manifest.plugin_id,
                plugin_version=policy.manifest.version,
                scope=policy.scope,
                trigger=policy.trigger,
                params=policy.params,
            )
            for policy in policies
        },
        base_seed=seed,
    )


def _slot_ms(flows: Sequence[_Flow]) -> int:
    """The length of a slot of the TDMA frame in milliseconds: one at least, and enough for the
    longest packet the scene sends to be over before the slot of the next node opens."""
    longest = max((_airtime_s(flow.packet_size_bytes, flow.mcs) for flow in flows), default=0.0)
    return max(1, math.ceil(longest * 1000.0 - 1e-9))


def _waveform_of(jammer: _Jammer) -> ModelSpecRef:
    if jammer.ew_params is not None:
        return ModelSpecRef(
            type="interf.ew_profile.v1", version=_PRIMITIVE_VERSION, params=jammer.ew_params
        )
    if not jammer.pulsed:
        return _model("jammer.barrage.v1")
    return _model(
        "jammer.pulsed.v1",
        pulse_period_s=jammer.pulse_period_s,
        duty_cycle=jammer.duty_cycle,
    )


def _one_id_each(
    section: str,
    names: Iterable[str],
    *,
    reason: str = "duplicate_id",
    twice_over: str = "two entries share the id",
) -> None:
    """Refuse two entries of a section that are named alike: by their id, or by what they join or
    emit from where ``twice_over`` says so."""
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise _refused(
                reason,
                f"{twice_over} in {section}: {name}; it names one thing",
                section=section,
                id=name,
            )
        seen.add(name)


def _verified(scenario: ScenarioSpec, registry: Mapping[tuple[str, str], PluginManifest]) -> None:
    """Compile the scenario with the real compiler, so that no scene leaves that it refuses.

    What the compiler refuses is made the composer's own refusal, which answers 400 and names its
    cause: a policy that is not as the compiler requires, two that write one knob on one target,
    or a MAC mounted at one end of a link alone.
    """
    try:
        compile_scenario(scenario, _capability(), plugins=registry or None)
    except WsimError as error:
        if isinstance(error, SingleWriterConflictError):
            reason = "single_writer_conflict"
        elif isinstance(error, TriggerPolicyViolationError):
            reason = "invalid_trigger"
        elif isinstance(error, ResourceNotFoundError):
            reason = "unknown_plugin"
        elif isinstance(error, CapabilityMismatchError):
            reason = "capability_mismatch"
        else:
            reason = "invalid_scene"
        raise _refused(
            reason,
            f"the compiler refused the scene: {error.message}",
            **{**error.details, "cause": error.error_code},
        ) from None


def _seed(base_seed: object) -> int:
    """The seed of the scene's random streams: a whole number from zero to what a 64-bit integer
    holds, and no ``bool``."""
    if isinstance(base_seed, bool) or not isinstance(base_seed, Integral):
        raise _refused(
            "invalid_seed",
            f"base_seed must be a whole number from 0 to {_MAX_INT64}; found {_shown(base_seed)}",
        )
    seed = int(base_seed)
    if not 0 <= seed <= _MAX_INT64:
        raise _refused(
            "invalid_seed",
            f"base_seed must be a whole number from 0 to {_MAX_INT64}; found {_shown(base_seed)}",
        )
    return seed


def _locked(venue: TwinVenue, nodes: Mapping[str, _Node]) -> None:
    """Every node the venue's ``Live Site`` locks is a node of the scene, and named by an id that
    says something."""
    boundary = venue.site_boundary
    locked = dict.fromkeys(boundary.locked_node_ids) if boundary.has_live_site else {}
    for node_id in locked:
        if not node_id.strip():
            raise _refused(
                "locked_node_id_blank",
                f"the Live Site of venue {venue.venue_id!r} locks a node by a blank id, and a node"
                " of a scene is named by an id that says something",
                venue_id=venue.venue_id,
            )
    missing = [node_id for node_id in locked if node_id not in nodes]
    if missing:
        raise _refused(
            "locked_node_missing",
            f"the Live Site of venue {venue.venue_id!r} locks {len(locked)} node(s),"
            f" {', '.join(locked)}, and the scene holds none named {', '.join(missing)}",
            venue_id=venue.venue_id,
            locked_node_ids=list(locked),
            missing_node_ids=missing,
        )


def _bounding_venue(
    name: str, seed: int, places: Sequence[Position], *, owner_scope: str | None = None
) -> TwinVenue:
    """A venue that is a box round ``places``, with a margin on every side."""
    lows = [min(place[axis] for place in places) for axis in range(3)]
    highs = [max(place[axis] for place in places) for axis in range(3)]
    margin = max(
        _VENUE_MARGIN_MIN_M,
        _VENUE_MARGIN_SHARE * max(high - low for low, high in zip(lows, highs, strict=True)),
    )
    bounds = (
        lows[0] - margin,
        highs[0] + margin,
        lows[1] - margin,
        highs[1] + margin,
        lows[2] - margin,
        highs[2] + margin,
    )
    payload: dict[str, Any] = {"name": name, "seed": seed, "bounds_m": bounds}
    if owner_scope is not None:
        payload["owner_scope"] = owner_scope
    identity = sha256_canonical(payload)
    return TwinVenue(
        venue_id=f"composed-{identity[:16]}",
        version="1.0.0",
        name=name,
        kind=VenueKind.CAMPUS_3D,
        seed=seed,
        bounds_m=bounds,
    )


def _described(error: ValidationError) -> str:
    """What Pydantic refused, field by field."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors()
    )


# ---------------------------------------------------------------------------
# 3. The composer
# ---------------------------------------------------------------------------


def compose_scenario(
    spec: Mapping[str, Any],
    *,
    venue: TwinVenue | None = None,
    base_seed: int = 1,
) -> TwinSceneBundle:
    """Compose a ``Twin Scene Bundle`` from the declaration ``spec``.

    ``spec`` is the mapping the docstring of the module describes: the nodes, and what joins,
    carries, jams and controls them. ``venue`` is the ``Twin Venue`` the scene stands in, or
    ``None`` for a scene in a venue made round its nodes by :func:`bounding_venue`. ``base_seed``
    seeds the random streams of a run of the scene.

    The declaration and the venue are not changed. Every refusal is a
    :class:`~wsim.contracts.SchemaValidationError` naming its ``reason``; the docstring of the
    module lists them.
    """
    _walkable(spec)
    fields = _fields(_mapping(spec, _At("spec")), _TOP_KEYS, _At("spec"))
    seed = _seed(base_seed)
    if venue is not None and not isinstance(venue, TwinVenue):
        raise _refused(
            "invalid_venue",
            "a scene is composed in a Twin Venue, as a store or an importer gives it",
        )
    try:
        return _composed(fields, venue, seed)
    except ValidationError as error:
        raise _refused(
            "invalid_scene", "what was declared is not a scene: " + _described(error)
        ) from None
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        # Nothing below raises these for a malformed declaration: one that reaches here is a
        # defect of the composer, and is still refused as the declaration's and never let out raw.
        # An overflow and a recursion are caught as well, since neither is a ``ValueError``: an
        # index too great to double overflows, and a tree too deep to copy recurses out of stack.
        raise _refused(
            "invalid_spec",
            f"the declaration could not be read: {type(error).__name__}: {error}",
            cause=type(error).__name__,
        ) from None


def _composed(fields: Mapping[str, Any], venue: TwinVenue | None, seed: int) -> TwinSceneBundle:
    """Build the scene once its seed and its venue are known to be readable."""
    spec_at = _At("spec")
    scenario_id = _text(_given(fields, "scenario_id", spec_at), _At("spec", "scenario_id"))
    duration_s = _number(
        _given(fields, "duration_s", spec_at),
        _At("spec", "duration_s"),
        above_zero=True,
        at_most=MAX_DURATION_S,
    )
    name = _text(fields.get("title", scenario_id), _At("spec", "title"))
    description = _text(fields.get("description", ""), _At("spec", "description"), blank=True)
    version = _text(fields.get("version", "1.0.0"), _At("spec", "version"))
    deduplicate_profiles = False
    if "deduplicate_profiles" in fields:
        if not isinstance(fields["deduplicate_profiles"], bool):
            raise _refused(
                "invalid_choice",
                "spec.deduplicate_profiles must be true or false",
                **_At("spec", "deduplicate_profiles").details(),
            )
        deduplicate_profiles = fields["deduplicate_profiles"]
    constellation_ref = (
        _text(fields["constellation_ref"], _At("spec", "constellation_ref"))
        if "constellation_ref" in fields
        else None
    )
    ground_origin: GroundOrigin | None = None
    if "ground_origin" in fields:
        go_at = _At("spec", "ground_origin")
        go_map = _fields(
            _mapping(fields["ground_origin"], go_at),
            ("latitude_deg", "longitude_deg", "altitude_m"),
            go_at,
        )
        if "altitude_m" in go_map:
            _number(go_map["altitude_m"], _At("spec", "ground_origin.altitude_m"))
        ground_origin = GroundOrigin(
            latitude_deg=_number(
                _given(go_map, "latitude_deg", go_at),
                _At("spec", "ground_origin.latitude_deg"),
                at_least=-90.0,
                at_most=90.0,
            ),
            longitude_deg=_number(
                _given(go_map, "longitude_deg", go_at),
                _At("spec", "ground_origin.longitude_deg"),
                at_least=-180.0,
                at_most=180.0,
            ),
        )
    elif (
        venue is not None
        and venue.coordinate_system.origin_wgs84 is not None
        and constellation_ref is not None
    ):
        lon0, lat0, _ = venue.coordinate_system.origin_wgs84
        ground_origin = GroundOrigin(latitude_deg=lat0, longitude_deg=lon0)
    manifest = _capability()
    has_explicit_links = "links" in fields
    has_constellation = constellation_ref is not None
    declared = [
        _node(
            entry,
            index,
            venue,
            manifest,
            has_explicit_links=has_explicit_links,
            has_constellation=has_constellation,
        )
        for index, entry in enumerate(
            _entries(
                _given(fields, "nodes", spec_at), "nodes", MAX_COMPOSED_NODES, "too_many_nodes"
            )
        )
    ]
    if not declared:
        raise _refused(
            "missing_field", "nodes holds no node; a scene has at least one", section="nodes"
        )
    _one_id_each("nodes", [node.node_id for node in declared])
    nodes = {node.node_id: node for node in declared}
    if venue is not None:
        _locked(venue, nodes)

    # -- what joins, carries, emits and controls
    if "links" in fields:
        links = [
            _link(entry, index, nodes, has_constellation=has_constellation)
            for index, entry in enumerate(
                _entries(fields["links"], "links", MAX_COMPOSED_LINKS, "too_many_links")
            )
        ]
    else:
        links = _automatic(declared)
        terminals = [node.node_id for node in declared if node.role is NodeRole.TERMINAL]
        gateways = [node for node in declared if node.role is NodeRole.GATEWAY]
        if terminals and not gateways:
            # Nothing is joined to a terminal where there is no gateway to join it to, and a
            # packet of its flows would then have no route at all.
            raise _refused(
                "invalid_link",
                "links is left out, so the scene joins every terminal to every gateway, and it"
                f" holds no gateway to join {', '.join(terminals)} to: declare the links, or"
                " give the scene a gateway",
                section="links",
                node_ids=terminals,
            )
        if len(links) > MAX_COMPOSED_LINKS:
            raise _refused(
                "too_many_links",
                f"the links a scene makes for itself number {len(links)}, and a scene holds at most"
                f" {MAX_COMPOSED_LINKS}: declare the links to make fewer",
                limit=MAX_COMPOSED_LINKS,
                asked=len(links),
            )
    flows = [
        _flow(entry, index, nodes, duration_s)
        for index, entry in enumerate(
            _entries(fields.get("flows"), "flows", MAX_COMPOSED_FLOWS, "too_many_flows")
        )
    ]
    jammers = [
        _jammer(entry, index, nodes, duration_s)
        for index, entry in enumerate(
            _entries(fields.get("jammers"), "jammers", MAX_COMPOSED_JAMMERS, "too_many_jammers")
        )
    ]
    entries = _entries(fields.get("plugins"), "plugins")
    registry = _registry() if entries else {}
    policies = [_plugin(entry, index, nodes, registry) for index, entry in enumerate(entries)]

    # -- the scene, compiled by the real compiler before it leaves
    read = _Read(
        scenario_id=scenario_id,
        duration_s=duration_s,
        version=version,
        environment=_environment_of(fields, declared, manifest),
        nodes=declared,
        links=links,
        flows=flows,
        jammers=jammers,
        policies=policies,
        deduplicate_profiles=deduplicate_profiles,
        constellation_ref=constellation_ref,
        ground_origin=ground_origin,
    )
    scenario = _scene(read, venue, seed)
    _verified(scenario, registry)
    if venue is None:
        venue = _bounding_venue(name, seed, [node.place for node in declared])
    return TwinSceneBundle(
        bundle_id=scenario_id,
        name=name,
        description=description,
        venue=TwinVenueRef(
            venue_id=venue.venue_id,
            version=venue.version,
            sha256=sha256_canonical(venue),
        ),
        scenario=scenario,
    )


def bounding_venue(bundle: TwinSceneBundle, *, owner_scope: str | None = None) -> TwinVenue:
    """The venue a scene composed without one stands in, built again from the scene itself.

    It is the venue the scene's ``TwinVenueRef`` names, under the same digest, so a store can
    hold it before the scene that names it is saved. A scene composed in a venue of its own is
    refused: that venue is the store's or the importer's to give. When ``owner_scope`` is given,
    builds a tenant-scoped bounding venue with an isolated ``composed-*`` id.
    """
    if not isinstance(bundle, TwinSceneBundle):
        raise _refused("invalid_scene", "bounding_venue gives the venue of a Twin Scene Bundle")
    places = [node.position_m for node in bundle.scenario.nodes.values()]
    venue = _bounding_venue(bundle.name, bundle.scenario.base_seed, places, owner_scope=owner_scope)
    if owner_scope is None and sha256_canonical(venue) != bundle.venue.sha256:
        raise _refused(
            "invalid_venue",
            f"scene {bundle.bundle_id!r} stands in a venue of its own, {bundle.venue.venue_id!r}:"
            " bounding_venue gives the venue of a scene composed without one",
            bundle_id=bundle.bundle_id,
        )
    return venue


_SCOPE_KEYS = ("node_ids", "interface_refs", "subnet_ids", "roles", "all_nodes")
_TRIGGER_KEYS = ("kind", "interval_ms", "event_kind", "min_cooldown_ms")
#: The roles of a node a flow may start from.
_CARRYING_ROLES = (NodeRole.GATEWAY, NodeRole.TERMINAL, NodeRole.RELAY, NodeRole.SATELLITE)
#: How far the venue made round a scene stands from its nodes: a tenth of its longest side, at
#: least a metre.
_VENUE_MARGIN_SHARE = 0.1
_VENUE_MARGIN_MIN_M = 1.0


__all__ = [
    "MAX_COMPOSED_FLOWS",
    "MAX_COMPOSED_JAMMERS",
    "MAX_COMPOSED_LINKS",
    "MAX_COMPOSED_MCS",
    "MAX_COMPOSED_NODES",
    "MAX_DECLARATION_DEPTH",
    "MAX_DURATION_S",
    "MAX_TOTAL_PRBS",
    "SUPPORTED_LINK_ROLES",
    "SUPPORTED_MAC_MODES",
    "SUPPORTED_ROLES",
    "bounding_venue",
    "compose_scenario",
]
