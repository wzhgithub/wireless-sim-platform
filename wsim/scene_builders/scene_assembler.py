"""A ``Twin Scene Bundle`` assembled from a ``Twin Venue`` by a template.

:func:`assemble_scene` makes a scene that runs in a venue whose caller designed no network: it
places the gateways and the terminals, joins them by ``Logical Link`` s, gives every terminal
traffic and binds the A3 handover policy. Nothing is read from disk or from a clock. The only
random numbers are drawn from the seeded stream of the venue, ``scene_assembler``, so the same
venue and the same arguments always make the same scene, under the same digest.

Three templates say what the scene is like:

* ``campus_grid`` — four gateways on a grid across the venue, fifteen metres above its floor and
  sending with 30 dBm, and six terminals that walk the venue's routes or stand where the stream
  scattered them. The path-loss exponent is 3.0.
* ``indoor_office`` — three gateways at ceiling level, three metres up and sending with 20 dBm,
  and four terminals 1.2 m above the floor, sending with 15 dBm. The exponent is 3.5.
* ``corridor_handover`` — three gateways evenly spaced along the venue's longest route, or along
  its longer axis when it has none, and two terminals that walk that corridor from its two ends,
  so that the policy hands each of them on from one gateway to the next. The exponent is 2.8.

Every node mounts one ``Radio Interface``, ``rf0``, in the band the caller names, with an isotropic
antenna, and its MAC is the caller's to choose by ``mac_mode``. The default, ``"tdma"``, mounts
``mac.tdma.v1``: a frame of ten milliseconds at least with a slot for every node, so that no two
of them are given the same slot however many there are. No slot is shorter than a millisecond,
which holds the 0.704 ms a 64-byte packet at MCS 0 is on the air, so with more than ten nodes the
frame grows by a millisecond a slot. The other mode, ``"ul_grant"``, mounts ``mac.ul_grant.v1``: a
gateway grants the uplinks of the terminals it serves, and its own packets, from ``total_prbs``
``Physical Resource Blocks`` in each slot of one millisecond, in the order ``ul_scheduler`` names,
by an equal turn (``"rr"``) or by proportional fairness (``"pf"``); a terminal sends only with a
grant. The gateways share the band, and each grants the uplink of its own cell without knowing of
the others, so every gateway after the first mounts a profile of its own, ``gateway-{node_id}``,
whose slot grid starts at its own share of a slot.

The gateways are peers. Each gateway that neighbours another on the layout is joined to it by
two ``Logical Link`` s of role ``relay``, and no ``RELAY`` node stands between them. A terminal
is linked to every gateway, so that it can be handed over to any of them, and sends to the
gateway nearest to where it stands at the start.

Every node says what kind of node it is in ``metadata["terminal_type"]``: a gateway is a
``base_station``, a terminal that stands still is ``fixed``, and one that walks a route is a
``vehicle`` where the route is taken at more than 3 m/s and a ``pedestrian`` otherwise.

A terminal that walks a route follows ``mob.waypoints.v1``. Its ``position_m`` is where it sets
out on the route, or the nearest clear place to it where a body stands on the route there, and
the corners it still reaches are written as offsets from that place, at the route's own speed.
The terminals that share a route set out at even distances along it, the first from its
beginning, the last from its end, and every second one walks it backwards. A terminal walks at
standing height above the venue's floor whatever height the route lies at, and a route is cut
where it leaves the venue, so that no node ever stands outside ``bounds_m``.

A node is never placed strictly inside the footprint of a box, a cylinder or a polygon, a
terminal on its route as much as a gateway or a terminal scattered over the ground. Where the
layout would put it there it is moved to the nearest clear place a bounded search finds, looking
out from that point in rings; where every point is covered, it stays where the layout put it.

What belongs to a ``Live Site`` is left as it is. The venue is never changed, and each node the
venue locks is the gateway of one of the first gateway slots, so that a scene made in that venue
holds every locked node and the store keeps it. The venue's own contract lets a locked id be
blank; a node of a scene cannot be named by nothing, so such an id is refused.

Every refusal is a :class:`~wsim.contracts.SchemaValidationError`, which answers 400, and names a
``reason`` in its ``details``: an option that makes no scene (``invalid_option``), a template that
is not one of the three (``unknown_template``), a MAC that is not one of the two
(``unknown_mac_mode``), an order a station does not grant by (``unknown_scheduler``), a count out
of range (``invalid_count`` or ``too_many_gateways``), fewer gateways than a ``Live Site`` locks
(``locked_node_count_exceeded``), parameters the handover policy does not take
(``invalid_policy_params``), and a venue in which the scene cannot be written to its contracts
(``invalid_scene``, which names the field that could not be written). No error of the contracts
themselves leaves this module.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Integral, Real
from typing import Any, Literal

from pydantic import ValidationError

from plugins_examples.handover_a3 import PLUGIN_ID, PLUGIN_VERSION, handover_a3_manifest
from wsim.compiler import validate_against_schema
from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    RadioInterfaceSpec,
    ScenarioSpec,
    SchemaValidationError,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueObstacle,
    VenueRoute,
    sha256_canonical,
)
from wsim.store.rng import SeededRng

TemplateName = Literal["campus_grid", "indoor_office", "corridor_handover"]
MacMode = Literal["tdma", "ul_grant"]
UplinkScheduler = Literal["rr", "pf"]

SUPPORTED_TEMPLATES: tuple[TemplateName, ...] = (
    "campus_grid",
    "indoor_office",
    "corridor_handover",
)
SUPPORTED_MAC_MODES: tuple[MacMode, ...] = ("tdma", "ul_grant")
#: The orders a station that grants the uplink grants by, as the Python engine names them.
SUPPORTED_SCHEDULERS: tuple[UplinkScheduler, ...] = ("rr", "pf")

MAX_GATEWAYS = 32
MAX_TERMINALS = 64
#: The most ``Physical Resource Blocks`` a station that grants the uplink may divide a slot into.
MAX_TOTAL_PRBS = 275

#: The only version of an ``Engine Primitive`` the Python engine implements.
_PRIMITIVE_VERSION = "1.0.0"
#: A TDMA frame has ten slots at least. Beyond ten slots it grows by a millisecond a slot, so that
#: no slot is shorter than the airtime of one 64-byte packet at MCS 0 (0.704 ms), and no
#: transmission runs on into the slot of another node.
_FRAME_SLOTS = 10
#: The slot of a station that grants the uplink, and the blocks it divides the slot into unless the
#: caller names another number.
_SLOT_S = 0.001
_TOTAL_PRBS = 50
#: The speed a route is taken at, in metres a second, above which a terminal that walks it is a
#: ``vehicle``; at it and below, a ``pedestrian``.
_VEHICLE_ABOVE_MPS = 3.0
#: How far the ground a layout uses lies from the bounds of a venue, as a share of each side.
_INSET = 0.1
#: The search for a clear place looks out from a covered point in this many rings, each a
#: thirty-second of the venue's width and depth further out, so that the last reaches halfway
#: across it.
_SEARCH_RINGS = 16
#: The directions of one ring, clockwise from east.
_DIRECTIONS: tuple[tuple[float, float], ...] = (
    (1.0, 0.0),
    (1.0, 1.0),
    (0.0, 1.0),
    (-1.0, 1.0),
    (-1.0, 0.0),
    (-1.0, -1.0),
    (0.0, -1.0),
    (1.0, -1.0),
)
#: The stream the scatter of the terminals is drawn from.
_STREAM = "scene_assembler"
#: How often the handover policy is asked to decide.
_DECISION_MS = 200.0

Position = tuple[float, float, float]


@dataclass(frozen=True)
class _Template:
    """What a template fixes besides where its nodes stand."""

    gateways: int
    terminals: int
    exponent: float
    gateway_dbm: float
    terminal_dbm: float
    gateway_lift_m: float
    terminal_lift_m: float


_TEMPLATES: Mapping[TemplateName, _Template] = {
    "campus_grid": _Template(4, 6, 3.0, 30.0, 20.0, 15.0, 1.5),
    "indoor_office": _Template(3, 4, 3.5, 20.0, 15.0, 3.0, 1.2),
    "corridor_handover": _Template(3, 2, 2.8, 27.0, 20.0, 15.0, 1.5),
}


# ---------------------------------------------------------------------------
# 1. The caller's options
# ---------------------------------------------------------------------------


def _refused(reason: str, message: str, **details: Any) -> SchemaValidationError:
    """A refusal that answers 400 and whose ``details`` name its ``reason``."""
    return SchemaValidationError(message, details={"reason": reason, **details})


def _described(error: ValidationError) -> str:
    """What Pydantic refused, field by field."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors()
    )


def _number(name: str, value: object, *, above_zero: bool) -> float:
    """``value`` as a finite number, above zero where ``above_zero`` says so, or a refusal.

    A ``bool`` is not a number here, whatever Python's own ``isinstance`` says of it, and neither
    is a whole number too large to be written as a finite one.
    """
    wanted = "a finite number above zero" if above_zero else "a finite number"
    if isinstance(value, bool) or not isinstance(value, Real):
        raise _refused("invalid_option", f"{name} must be {wanted}; found {value!r}", option=name)
    try:
        number = float(value)
    except OverflowError:
        raise _refused("invalid_option", f"{name} must be {wanted}", option=name) from None
    if not math.isfinite(number) or (above_zero and number <= 0.0):
        raise _refused("invalid_option", f"{name} must be {wanted}; found {value!r}", option=name)
    return number


def _whole(name: str, value: object) -> int:
    """``value`` as a whole number that is no ``bool``, or a refusal."""
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise _refused(
            "invalid_option", f"{name} must be a whole number; found {value!r}", option=name
        )
    return int(value)


def _text(name: str, value: object, *, blank: bool = False) -> str:
    """``value`` as text, which says something unless ``blank`` allows it to be empty."""
    if not isinstance(value, str) or (not blank and not value.strip()):
        wanted = "text" if blank else "text that says something"
        raise _refused("invalid_option", f"{name} must be {wanted}; found {value!r}", option=name)
    return value


def _mac_mode(mode: object) -> MacMode:
    """``mode`` as one of the two MACs the nodes of a scene can mount, or a refusal."""
    if mode not in SUPPORTED_MAC_MODES:
        raise _refused(
            "unknown_mac_mode",
            f"mac_mode names one of {', '.join(SUPPORTED_MAC_MODES)}, the MACs the nodes of a scene"
            f" mount; {mode!r} is none of them",
            option="mac_mode",
        )
    return mode


def _scheduler(order: object) -> UplinkScheduler:
    """``order`` as one of the orders a station that grants the uplink grants by, or a refusal."""
    if order not in SUPPORTED_SCHEDULERS:
        raise _refused(
            "unknown_scheduler",
            f"ul_scheduler names one of {', '.join(SUPPORTED_SCHEDULERS)}, the orders a station"
            f" that grants the uplink grants by; {order!r} is none of them",
            option="ul_scheduler",
        )
    return order


def _blocks(count: object) -> int:
    """``count`` as a number of ``Physical Resource Blocks`` a slot can be divided into, which is
    from one to :data:`MAX_TOTAL_PRBS`, or a refusal."""
    blocks = _whole("total_prbs", count)
    if not 1 <= blocks <= MAX_TOTAL_PRBS:
        raise _refused(
            "invalid_count",
            f"total_prbs must be from 1 to {MAX_TOTAL_PRBS}; found {blocks}",
            limit=MAX_TOTAL_PRBS,
            option="total_prbs",
        )
    return blocks


def _policy_params(given: Mapping[str, Any] | None) -> dict[str, Any]:
    """The parameters of the handover policy, checked against the schema the policy declares.

    ``None`` is no parameters. Refused is anything that is no mapping, a key the policy does not
    take, and a value the policy does not take for a key. A whole number greater than any float
    is refused too: the policy reads each of its numbers as a float, and such a number cannot be
    written as one.
    """
    if given is None:
        return {}
    if not isinstance(given, Mapping):
        raise _refused(
            "invalid_policy_params",
            f"the parameters of the handover policy are given as a mapping; found {given!r}",
        )
    params = dict(given)
    try:
        validate_against_schema(
            params, handover_a3_manifest().config_schema, subject="the handover policy's parameters"
        )
    except SchemaValidationError as error:
        raise _refused("invalid_policy_params", error.message) from None
    if any(type(value) is int and abs(value) > sys.float_info.max for value in params.values()):
        raise _refused(
            "invalid_policy_params",
            "a parameter of the handover policy must be a number a float can hold",
        )
    return params


# ---------------------------------------------------------------------------
# 2. The ground of a venue
# ---------------------------------------------------------------------------


def _between(low: float, high: float, share: float) -> float:
    """The number ``share`` of the way from ``low`` to ``high``.

    It is written as a weighted mean of the two ends and not as ``low + share * (high - low)``.
    The width of a venue can be too great to be written down as one number, while every place
    inside it can be.
    """
    return low * (1.0 - share) + high * share


def _half(low: float, high: float) -> float:
    """Half the way from ``low`` to ``high``, which is a number whenever both ends are."""
    return _between(low, high, 0.5) - low


def _across(share: float) -> float:
    """A share of the ground a venue leaves for its layout, written as a share of the way across
    the venue itself, which leaves a tenth of the way in from either side."""
    return _INSET + (1.0 - 2.0 * _INSET) * share


def _covered(obstacle: VenueObstacle, x: float, y: float) -> bool:
    """Whether the ground an obstacle covers has ``(x, y)`` strictly inside it.

    A polygon is where its footprint says, by the crossings of a ray cast east from the point. A
    box is taken as it stands when it is turned about the vertical alone. A cylinder covers a
    disc; the other two shapes are centred on ``position_m``, and each of the first two of
    ``size_m`` is twice its half-extent.
    """
    if obstacle.shape == "polygon":
        corners = obstacle.footprint_m or ()
        crossings = 0
        for (ax, ay), (bx, by) in zip(corners, (*corners[1:], corners[0]), strict=True):
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                crossings += 1
        return crossings % 2 == 1
    centre_x, centre_y = obstacle.position_m[:2]
    across, along = x - centre_x, y - centre_y
    if obstacle.shape == "cylinder":
        return math.hypot(across, along) < obstacle.size_m[0] / 2.0
    turn = math.radians(obstacle.rotation_deg[2])
    turned_across = abs(across * math.cos(turn) + along * math.sin(turn))
    turned_along = abs(along * math.cos(turn) - across * math.sin(turn))
    return turned_across < obstacle.size_m[0] / 2.0 and turned_along < obstacle.size_m[1] / 2.0


def _reach(obstacle: VenueObstacle) -> tuple[float, float, float, float]:
    """The least box on the ground, with its sides along the venue's axes, that holds all the
    ground an obstacle covers: ``(west, south, east, north)``.

    A body that is turned, or round, is held by the square about its centre that reaches its
    furthest corner, so that no point it covers lies outside the box.
    """
    if obstacle.footprint_m:
        xs = [x for x, _ in obstacle.footprint_m]
        ys = [y for _, y in obstacle.footprint_m]
        return (min(xs), min(ys), max(xs), max(ys))
    centre_x, centre_y = obstacle.position_m[:2]
    radius = math.hypot(obstacle.size_m[0], obstacle.size_m[1]) / 2.0
    return (centre_x - radius, centre_y - radius, centre_x + radius, centre_y + radius)


class _Ground:
    """The ground of a venue, as a place to put nodes in.

    A place is clear when no obstacle covers it and no node placed before stands close to it. The
    distance between two nodes is taken in three dimensions: a gateway high above a point of a
    route does not keep a terminal from setting out there. The search for a clear place near a
    covered one looks out from it in rings, each a thirty-second of the venue's width and depth
    further out, in a fixed order of directions, so that the same covered point always leads to
    the same place. It looks inside the bounds alone.
    """

    def __init__(self, venue: TwinVenue) -> None:
        self.min_x, self.max_x, self.min_y, self.max_y, self.min_z, self.max_z = venue.bounds_m
        self._bodies = tuple((_reach(obstacle), obstacle) for obstacle in venue.obstacles)
        self._placed: list[Position] = []
        self._apart = min(
            1.0, 0.25 * min(_half(self.min_x, self.max_x), _half(self.min_y, self.max_y))
        )
        self._step_x = _half(self.min_x, self.max_x) / _SEARCH_RINGS
        self._step_y = _half(self.min_y, self.max_y) / _SEARCH_RINGS

    def height(self, lift_m: float) -> float:
        """A height ``lift_m`` above the venue's floor, which is its ceiling where that is lower."""
        return min(self.max_z, self.min_z + lift_m)

    def at(self, west: float, south: float) -> tuple[float, float]:
        """The point ``west`` of the way across the venue from its west side and ``south`` of the
        way from its south side."""
        return (
            _between(self.min_x, self.max_x, west),
            _between(self.min_y, self.max_y, south),
        )

    def cut(self, corner: Position) -> Position:
        """``corner`` brought back inside the bounds where it lies outside them."""
        return (
            min(max(corner[0], self.min_x), self.max_x),
            min(max(corner[1], self.min_y), self.max_y),
            corner[2],
        )

    def place(self, x: float, y: float, z: float) -> Position:
        """A clear place at height ``z``, the nearest the search finds to ``(x, y)``.

        Where the search finds none, ``(x, y)`` itself is taken, brought inside the bounds: a
        venue may be covered everywhere, and a scene in it is still made.
        """
        x = min(max(x, self.min_x), self.max_x)
        y = min(max(y, self.min_y), self.max_y)
        for ring in range(_SEARCH_RINGS + 1):
            for step_x, step_y in _DIRECTIONS if ring else ((0.0, 0.0),):
                at_x = x + step_x * ring * self._step_x
                at_y = y + step_y * ring * self._step_y
                if self._inside(at_x, at_y) and self._clear(at_x, at_y, z):
                    self._placed.append((at_x, at_y, z))
                    return (at_x, at_y, z)
        self._placed.append((x, y, z))
        return (x, y, z)

    def _inside(self, x: float, y: float) -> bool:
        return self.min_x <= x <= self.max_x and self.min_y <= y <= self.max_y

    def _clear(self, x: float, y: float, z: float) -> bool:
        if any(math.dist((x, y, z), other) < self._apart for other in self._placed):
            return False
        return not any(
            west <= x <= east and south <= y <= north and _covered(obstacle, x, y)
            for (west, south, east, north), obstacle in self._bodies
        )


def _rows_and_columns(count: int, ground: _Ground) -> tuple[int, int]:
    """The rows and columns of as square a grid as holds ``count`` things across the ground a
    venue leaves for its layout: as many rows as the venue is deep for its width."""
    if count == 1:
        return (1, 1)
    log_ratio = (
        math.log(count)
        + math.log(ground.max_y - ground.min_y)
        - math.log(ground.max_x - ground.min_x)
    )
    if math.isnan(log_ratio):
        log_ratio = math.log(count)  # both sides are too long to be written: taken as one
    rows = math.ceil(math.exp(min(0.5 * log_ratio, math.log(count))))
    return (max(1, rows), math.ceil(count / max(1, rows)))


def _cells(count: int, ground: _Ground) -> list[tuple[float, float, float, float]]:
    """The cell of the grid across the ground a venue leaves for its layout that each of ``count``
    things is given: where its south-west corner stands and how wide and deep it is, as shares of
    that ground. A last row that is not full is spread over the whole width, centred."""
    rows, columns = _rows_and_columns(count, ground)
    cells: list[tuple[float, float, float, float]] = []
    for index in range(count):
        row, column = divmod(index, columns)
        in_row = min(columns, count - row * columns)
        cells.append((column / in_row, row / rows, 1.0 / in_row, 1.0 / rows))
    return cells


def _backhaul(count: int, ground: _Ground, *, line: bool) -> list[tuple[int, int]]:
    """Which gateways are joined by the backhaul, as pairs of gateway slots: neighbours on the
    layout, so that all of them are joined into one network and none is a centre."""
    if line:
        return [(index, index + 1) for index in range(count - 1)]
    columns = _rows_and_columns(count, ground)[1]
    beside = [
        (index, index + 1)
        for index in range(count - 1)
        if index // columns == (index + 1) // columns
    ]
    return [*beside, *((index, index + columns) for index in range(count - columns))]


# ---------------------------------------------------------------------------
# 3. Routes
# ---------------------------------------------------------------------------


def _moved(start: Position, end: Position, share: float) -> Position:
    """The point ``share`` of the way from ``start`` to ``end``."""
    return (
        _between(start[0], end[0], share),
        _between(start[1], end[1], share),
        _between(start[2], end[2], share),
    )


def _sets_out(corners: Sequence[Position], share: float) -> tuple[Position, int]:
    """Where a node sets out that walks ``corners`` from ``share`` of the way along them, and the
    leg it sets out on."""
    legs = list(zip(corners, corners[1:], strict=False))
    lengths = [math.dist(start, end) for start, end in legs]
    remaining = share * sum(lengths)
    leg = len(legs) - 1
    for candidate, length in enumerate(lengths):
        if remaining <= length:
            leg = candidate
            break
        remaining -= length
    reached = 0.0 if lengths[leg] <= 0.0 else remaining / lengths[leg]
    if not math.isfinite(reached):
        reached = float(remaining > 0.0)  # a route too long to be measured: the end of its leg
    return (_moved(*legs[leg], min(max(reached, 0.0), 1.0)), leg)


def _along(corners: Sequence[Position], share: float) -> Position:
    """The point ``share`` of the way along ``corners``."""
    return _sets_out(corners, share)[0]


def _walk(
    corners: Sequence[Position], share: float, *, closed: bool
) -> tuple[Position, list[Position]]:
    """Where a node sets out that walks ``corners`` from ``share`` of the way along them, and the
    corners of the route it reaches from there.

    A closed route is gone round again, back to where the node set out; an open one ends at its
    last corner, where the node stays. Nothing is left to reach where the node sets out from the
    last corner of an open route, and an empty list comes back.
    """
    start, leg = _sets_out(corners, share)
    reached = list(corners[leg + 1 :])
    if closed:
        reached.extend(corners[: leg + 1])
    # A corner the node stands on already is no corner to reach: where the node sets out from a
    # corner of a closed route, the way back from the last corner to that corner closes the loop.
    return start, [corner for corner in reached if corner != start]


def _offsets_from(
    place: Position, corners: Sequence[Position], *, start_z: float | None = None
) -> list[list[float]]:
    """The corners of a walk as ``mob.waypoints.v1`` takes them: offsets from the node's own
    place, the place itself first. Flat ground routes preserve the node's starting height while 3D
    routes (e.g. UAV climb/descent) preserve relative Z deltas. With no corner to reach the place
    is written twice over, and the node stays where it is."""
    if not corners:
        return [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    ref_z = corners[0][2] if start_z is None else start_z
    is_3d = any(corner[2] != ref_z for corner in corners)
    return [
        [0.0, 0.0, 0.0],
        *[
            [corner[0] - place[0], corner[1] - place[1], (corner[2] - ref_z) if is_3d else 0.0]
            for corner in corners
        ],
    ]


def _length_of(route: VenueRoute) -> float:
    return sum(
        math.dist(a, b) for a, b in zip(route.waypoints_m, route.waypoints_m[1:], strict=False)
    )


def _corridor_of(venue: TwinVenue, ground: _Ground) -> VenueRoute:
    """The corridor a scene of handover is laid along: the venue's longest route or, where it has
    none, a line through the middle of the ground it leaves for a layout along its longer side.
    That line is walked at the pace ``mob.waypoints.v1`` takes when none is named."""
    if venue.routes:
        return max(venue.routes, key=_length_of)
    wide = _half(ground.min_x, ground.max_x) >= _half(ground.min_y, ground.max_y)
    start = ground.at(_INSET, 0.5) if wide else ground.at(0.5, _INSET)
    end = ground.at(1.0 - _INSET, 0.5) if wide else ground.at(0.5, 1.0 - _INSET)
    return VenueRoute(
        route_id="corridor",
        waypoints_m=((*start, ground.min_z), (*end, ground.min_z)),
    )


# ---------------------------------------------------------------------------
# 4. The scene
# ---------------------------------------------------------------------------


def _model(primitive: str, **params: Any) -> ModelSpecRef:
    """A reference to an ``Engine Primitive`` of the Python engine, with its parameters."""
    return ModelSpecRef(type=primitive, version=_PRIMITIVE_VERSION, params=params)


def _tdma_mac(slots_per_frame: int) -> ModelSpecRef:
    """``mac.tdma.v1``: a frame with a slot for every node of the scene, none shorter than a
    millisecond, so that each holds one packet of the scene."""
    frame_duration_s = max(0.01, slots_per_frame * 0.001)
    return _model("mac.tdma.v1", frame_duration_s=frame_duration_s, slots_per_frame=slots_per_frame)


def _granting_mac(
    scheduler: UplinkScheduler, total_prbs: int, *, offset_s: float = 0.0
) -> ModelSpecRef:
    """``mac.ul_grant.v1`` as a gateway mounts it: the slot of its cell and where on the band
    of slots its grid starts, the blocks the slot is divided into, and the order they are
    granted in."""
    return _model(
        "mac.ul_grant.v1",
        slot_duration_s=_SLOT_S,
        slot_offset_s=offset_s,
        total_prbs=total_prbs,
        scheduler=scheduler,
    )


def _granted_mac() -> ModelSpecRef:
    """``mac.ul_grant.v1`` as a terminal mounts it: nothing of its own. The slot and the order are
    the station's, and a terminal sends only with a grant."""
    return _model("mac.ul_grant.v1")


def _radio(power_dbm: float, band: tuple[float, float], mac: ModelSpecRef) -> RadioInterfaceSpec:
    """The one ``Radio Interface`` a node mounts: an isotropic antenna and the ``mac`` given."""
    return RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=power_dbm,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=mac,
    )


def _too_many_gateways(asked: int) -> SchemaValidationError:
    """A refusal of more gateways than any scene holds."""
    return _refused(
        "too_many_gateways",
        f"a scene holds at most {MAX_GATEWAYS} gateways; {asked} were asked for",
        limit=MAX_GATEWAYS,
    )


def _locked(venue: TwinVenue) -> tuple[str, ...]:
    """The ids of the nodes the venue's ``Live Site`` locks, each once, in the order it locks them.

    The venue's own contract lets an id be blank. A node of a scene cannot be named by nothing,
    so a blank id is refused here, by the assembler, rather than by the contract of the node.
    """
    boundary = venue.site_boundary
    locked = tuple(dict.fromkeys(boundary.locked_node_ids)) if boundary.has_live_site else ()
    if any(not entry.strip() for entry in locked):
        raise _refused(
            "invalid_option",
            "the Live Site of this venue locks a node by an id that is blank, and a node of a"
            " scene is named by an id that says something",
            option="site_boundary.locked_node_ids",
        )
    return locked


def _counts(
    locked: Sequence[str], layout: _Template, gateways: int | None, terminals: int | None
) -> tuple[int, int]:
    """How many gateways and terminals the scene holds, from what the caller asked for and from
    what the template gives: ``(gateways, terminals)``.

    Left out, the count of gateways is the template's own, or however many nodes the ``Live Site``
    locks where that is more, so that each of them has a gateway to be. A count asked for below
    that is refused, and so is a ``Live Site`` that locks more nodes than any scene holds gateways.
    """
    if gateways is None:
        if len(locked) > MAX_GATEWAYS:
            raise _too_many_gateways(len(locked))
        stations = max(layout.gateways, len(locked))
    else:
        stations = _whole("num_gateways", gateways)
        if stations < 1:
            raise _refused(
                "invalid_count",
                f"num_gateways must be at least 1; found {stations}",
                option="num_gateways",
            )
        if stations > MAX_GATEWAYS:
            raise _too_many_gateways(stations)
        if stations < len(locked):
            raise _refused(
                "locked_node_count_exceeded",
                f"the Live Site of this venue locks {len(locked)} nodes, and a scene needs as many"
                f" gateways to hold them; {stations} were asked for",
                locked_node_ids=list(locked),
            )
    devices = layout.terminals if terminals is None else _whole("num_terminals", terminals)
    if not 1 <= devices <= MAX_TERMINALS:
        raise _refused(
            "invalid_count",
            f"num_terminals must be from 1 to {MAX_TERMINALS}; found {devices}",
            limit=MAX_TERMINALS,
            option="num_terminals",
        )
    return stations, devices


def _gateway_places(
    stations: int, ground: _Ground, corridor: VenueRoute | None, z: float
) -> list[Position]:
    """Where the gateways stand, at height ``z``: evenly spaced along ``corridor``, with room left
    beyond each end of it, or on a grid across the ground the venue leaves for a layout. Each is
    brought out of whatever stands where the layout puts it."""
    if corridor is not None:
        line = [ground.cut(corner) for corner in corridor.waypoints_m]
        wanted = [_along(line, (index + 1) / (stations + 1)) for index in range(stations)]
    else:
        wanted = [
            (*ground.at(_across(west + width / 2.0), _across(south + depth / 2.0)), z)
            for west, south, width, depth in _cells(stations, ground)
        ]
    return [ground.place(x, y, z) for x, y, _ in wanted]


@dataclass(frozen=True)
class _Walk:
    """A walk along a route: the route, and the corners still to be reached from where it begins."""

    route: VenueRoute
    offsets: list[list[float]]


def _terminals(
    devices: int, routes: Sequence[VenueRoute], ground: _Ground, z: float, stream: SeededRng
) -> list[tuple[Position, _Walk | None]]:
    """Where each terminal stands, at height ``z``, and the route it walks where it walks one.

    In a venue with routes every terminal walks one. Those that share a route are dealt along it
    at even distances, the first from its beginning and the last from its end, and every second
    one walks it backwards. In a venue without a route the terminals stand still, each scattered
    by the stream over the ground of its own cell.

    Every terminal is set down through :meth:`_Ground.place`, a terminal on its route as much as
    any other: where a body stands on the place the route deals it, it is set down beside it, and
    the corners of its walk are written from the place it was set down at.
    """
    if not routes:
        scattered: list[tuple[Position, _Walk | None]] = []
        for west, south, width, depth in _cells(devices, ground):
            jitter_x = stream.uniform(0.25, 0.75)
            jitter_y = stream.uniform(0.25, 0.75)
            at = ground.at(_across(west + width * jitter_x), _across(south + depth * jitter_y))
            scattered.append((ground.place(*at, z), None))
        return scattered
    dealt: list[tuple[Position, _Walk | None]] = []
    used = min(len(routes), devices)
    for index in range(devices):
        route = routes[index % used]
        sharing = len(range(index % used, devices, used))
        number = index // used
        share = number / (sharing - 1) if sharing > 1 else 0.0
        corners = [ground.cut(corner) for corner in route.waypoints_m]
        if number % 2:
            corners.reverse()
            share = 1.0 - share
        start, reached = _walk(corners, share, closed=route.closed_loop)
        place = ground.place(start[0], start[1], z)
        dealt.append((place, _Walk(route, _offsets_from(place, reached, start_z=start[2]))))
    return dealt


def _names(locked: Sequence[str], stations: int, devices: int) -> tuple[list[str], list[str]]:
    """The ids of the gateways and of the terminals.

    The nodes a ``Live Site`` locks name the first gateways. The rest are numbered from zero,
    passing over any id a locked node already has, so that no two nodes of a scene share an id.
    """
    taken = set(locked)

    def numbered(prefix: str, names: list[str], count: int) -> None:
        index = 0
        while len(names) < count:
            if (name := f"{prefix}_{index}") not in taken:
                names.append(name)
                taken.add(name)
            index += 1

    station_ids = list(locked)
    device_ids: list[str] = []
    numbered("gw", station_ids, stations)
    numbered("term", device_ids, devices)
    return station_ids, device_ids


def assemble_scene(
    venue: TwinVenue,
    *,
    template: TemplateName = "campus_grid",
    bundle_id: str,
    name: str,
    description: str = "",
    duration_s: float = 10.0,
    num_gateways: int | None = None,
    num_terminals: int | None = None,
    band_center_hz: float = 2.4e9,
    bandwidth_hz: float = 20e6,
    tx_power_dbm: float | None = None,
    rate_pps: float = 20.0,
    enable_handover: bool = True,
    policy_params: Mapping[str, Any] | None = None,
    seed: int | None = None,
    mac_mode: MacMode = "tdma",
    ul_scheduler: UplinkScheduler = "rr",
    total_prbs: int = 50,
) -> TwinSceneBundle:
    """Assemble a scene that runs in ``venue``, laid out after ``template``.

    The scene is named ``bundle_id`` and ``name``, says ``description`` of itself, and runs for
    ``duration_s`` seconds. It holds ``num_gateways`` gateways and ``num_terminals`` terminals,
    or as many as the template gives when either is left out; the count of gateways then rises to
    hold every node the venue's ``Live Site`` locks, and each of those names one of the first
    gateways. Every ``Radio Interface`` works in ``band_center_hz`` with ``bandwidth_hz``, and
    sends with ``tx_power_dbm`` where it is given and otherwise with the power the template gives
    its kind of node. Each terminal sends ``rate_pps`` packets a second, from the start of the run
    to its end, to the gateway nearest to where it stands at the start.

    ``mac_mode`` chooses the MAC every node mounts. ``"tdma"``, the default, shares the band by a
    frame with a slot for every node. ``"ul_grant"`` has each gateway grant the uplinks of the
    terminals it serves, and its own packets, from ``total_prbs`` ``Physical Resource Blocks`` in
    each slot of one millisecond, in the order ``ul_scheduler`` names, ``"rr"`` or ``"pf"``. The
    three options are checked whatever the mode: an unknown mode or order, or a number of
    blocks that is not a whole number from 1 to :data:`MAX_TOTAL_PRBS`, is refused before
    anything is built — in the default mode too, where the order and the blocks would otherwise
    be ignored.

    With ``enable_handover`` the A3 handover policy is bound over every node and asked every
    200 ms, with ``policy_params`` as its parameters; it names no destination of its own, so that
    with several gateways every destination of a terminal is redirected alike. The scene is
    seeded with ``seed``, or with the venue's own seed where none is given.

    The venue is not changed. Every refusal is named in the docstring of the module.
    """
    if template not in SUPPORTED_TEMPLATES:
        raise _refused(
            "unknown_template",
            f"a scene is assembled by one of {', '.join(SUPPORTED_TEMPLATES)};"
            f" {template!r} is none of them",
        )
    if not isinstance(venue, TwinVenue):
        raise _refused("invalid_option", "a scene is assembled in a Twin Venue", option="venue")
    layout = _TEMPLATES[template]
    seconds = _number("duration_s", duration_s, above_zero=True)
    band = (
        _number("band_center_hz", band_center_hz, above_zero=True),
        _number("bandwidth_hz", bandwidth_hz, above_zero=True),
    )
    packets_a_second = _number("rate_pps", rate_pps, above_zero=True)
    power = (
        None if tx_power_dbm is None else _number("tx_power_dbm", tx_power_dbm, above_zero=False)
    )
    mac = _mac_mode(mac_mode)
    scheduler = _scheduler(ul_scheduler)
    blocks = _blocks(total_prbs)
    run_seed = venue.seed if seed is None else _whole("seed", seed)
    if run_seed < 0:
        raise _refused(
            "invalid_option", f"seed must be zero or more; found {run_seed}", option="seed"
        )
    if not isinstance(enable_handover, bool):
        raise _refused(
            "invalid_option",
            f"enable_handover must be true or false; found {enable_handover!r}",
            option="enable_handover",
        )
    params = _policy_params(policy_params)
    bundle_id = _text("bundle_id", bundle_id)
    name = _text("name", name)
    description = _text("description", description, blank=True)

    locked = _locked(venue)
    stations, devices = _counts(locked, layout, num_gateways, num_terminals)

    # Everything from here on builds the scene, and a contract may refuse what it is given.
    # That refusal is made the assembler's own: it leaves as a typed one that says what was
    # refused and where.
    try:
        # -- the layout
        ground = _Ground(venue)
        corridor = _corridor_of(venue, ground) if template == "corridor_handover" else None
        station_z = ground.height(layout.gateway_lift_m)
        device_z = ground.height(layout.terminal_lift_m)
        station_places = _gateway_places(stations, ground, corridor, station_z)
        routes = [corridor] if corridor is not None else list(venue.routes)
        terminals = _terminals(devices, routes, ground, device_z, SeededRng(run_seed, _STREAM))
        station_ids, device_ids = _names(locked, stations, devices)

        # -- profiles and nodes
        if mac == "tdma":
            station_mac = terminal_mac = _tdma_mac(max(_FRAME_SLOTS, stations + devices))
        else:
            # The compiler requires the MAC at both ends of every link: a terminal waits for the
            # grants of the gateway it sends to.
            station_mac = _granting_mac(scheduler, blocks)
            terminal_mac = _granted_mac()
        gateway_dbm = layout.gateway_dbm if power is None else power
        gateway_radio = _radio(gateway_dbm, band, station_mac)
        terminal_radio = _radio(layout.terminal_dbm if power is None else power, band, terminal_mac)
        profiles: dict[str, NodeProfile] = {
            "gateway": NodeProfile(
                profile_id="gateway",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(gateway_radio,),
            ),
            "terminal": NodeProfile(
                profile_id="terminal",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(terminal_radio,),
            ),
        }
        nodes: dict[str, HeterogeneousNodeSpec] = {}
        for index, (node_id, place) in enumerate(zip(station_ids, station_places, strict=True)):
            profile_id = "gateway"
            if mac != "tdma" and index:
                # The gateways share the band, and each grants the uplink of its own cell without
                # knowing of the others. The slot grid of every cell after the first starts at its
                # own share of a slot, so that the grants of neighbouring cells do not all begin on
                # the same symbols and speak over one another.
                profile_id = f"gateway-{node_id}"
                offset_s = index * _SLOT_S / stations
                profiles[profile_id] = NodeProfile(
                    profile_id=profile_id,
                    role=NodeRole.GATEWAY,
                    mobility=_model("mob.static.v1"),
                    interfaces=(
                        _radio(
                            gateway_dbm,
                            band,
                            _granting_mac(scheduler, blocks, offset_s=offset_s),
                        ),
                    ),
                )
            nodes[node_id] = HeterogeneousNodeSpec(
                node_id=node_id,
                profile_id=profile_id,
                position_m=place,
                metadata={"terminal_type": "base_station"},
            )
        for node_id, (place, walk) in zip(device_ids, terminals, strict=True):
            profile_id, metadata = "terminal", {"terminal_type": "fixed"}
            if walk is not None:
                route = walk.route
                profile_id = f"terminal-{node_id}"
                profiles[profile_id] = NodeProfile(
                    profile_id=profile_id,
                    role=NodeRole.TERMINAL,
                    mobility=_model(
                        "mob.waypoints.v1",
                        waypoints_m=walk.offsets,
                        speed_mps=route.default_speed_mps,
                        closed_loop=route.closed_loop,
                    ),
                    interfaces=(terminal_radio,),
                )
                # The type follows the speed of the route the terminal walks, which is the speed
                # its own mobility moves it at, and not the template of the scene.
                metadata = {
                    "terminal_type": (
                        "vehicle" if route.default_speed_mps > _VEHICLE_ABOVE_MPS else "pedestrian"
                    ),
                    "route_id": route.route_id,
                    "speed_mps": str(route.default_speed_mps),
                }
            nodes[node_id] = HeterogeneousNodeSpec(
                node_id=node_id, profile_id=profile_id, position_m=place, metadata=metadata
            )

        # -- links: gateways as peers over the backhaul, and every terminal with every gateway
        ids = [*station_ids, *device_ids]
        links: dict[str, LogicalLinkSpec] = {}

        def joined(link_id: str, source: int, target: int, role: LinkRole) -> None:
            links[link_id] = LogicalLinkSpec(
                link_id=link_id,
                src_node_id=ids[source],
                src_interface_id="rf0",
                dst_node_id=ids[target],
                dst_interface_id="rf0",
                link_role=role,
            )

        for first, second in _backhaul(stations, ground, line=corridor is not None):
            joined(f"backhaul-{first}-{second}", first, second, LinkRole.RELAY)
            joined(f"backhaul-{second}-{first}", second, first, LinkRole.RELAY)
        for device in range(devices):
            for station in range(stations):
                # An uplink and a downlink are named apart, so that no two links share an id.
                joined(f"up-{device}-{station}", stations + device, station, LinkRole.ACCESS)
                joined(f"down-{station}-{device}", station, stations + device, LinkRole.ACCESS)

        # -- traffic: each terminal to the gateway nearest to where it stands at the start
        flows: dict[str, TrafficFlowSpec] = {}
        for index, node_id in enumerate(device_ids):
            place = terminals[index][0]
            nearest = min(
                range(stations), key=lambda slot: (math.dist(place, station_places[slot]), slot)
            )
            flow_id = f"flow-{index}"
            flows[flow_id] = TrafficFlowSpec(
                flow_id=flow_id,
                src_node_id=node_id,
                dst_node_id=station_ids[nearest],
                model=_model("traffic.cbr.v1", rate_pps=packets_a_second),
                start_s=0.0,
                stop_s=seconds,
                packet_size_bytes=64,
                mcs=0,
            )

        bindings: dict[str, PluginBinding] = {}
        if enable_handover:
            bindings["handover"] = PluginBinding(
                instance_id="handover",
                plugin_id=PLUGIN_ID,
                plugin_version=PLUGIN_VERSION,
                scope=ControlScope(all_nodes=True),
                trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=_DECISION_MS),
                params=params,
            )

        return TwinSceneBundle(
            bundle_id=bundle_id,
            name=name,
            description=description,
            venue=TwinVenueRef(
                venue_id=venue.venue_id,
                version=venue.version,
                sha256=sha256_canonical(venue),
            ),
            scenario=ScenarioSpec(
                scenario_id=bundle_id,
                duration_s=seconds,
                environment=EnvironmentSpec(
                    propagation=_model("prop.log_distance.v1", exponent=layout.exponent)
                ),
                node_profiles=profiles,
                nodes=nodes,
                logical_links=links,
                traffic_flows=flows,
                plugin_bindings=bindings,
                base_seed=run_seed,
            ),
        )
    except ValidationError as error:
        raise _refused(
            "invalid_scene",
            "what was assembled in this venue is not a scene: " + _described(error),
        ) from error


__all__ = [
    "MAX_GATEWAYS",
    "MAX_TERMINALS",
    "SUPPORTED_TEMPLATES",
    "TemplateName",
    "assemble_scene",
]
