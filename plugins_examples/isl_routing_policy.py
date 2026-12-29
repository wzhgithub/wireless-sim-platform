"""``ControlPolicyPlugin``: the handover between satellites that reads the links between them.

``IslRoutingPolicy`` runs in the ``mobility_handover`` stage and names, for every terminal of its
``Control Scope``, the ``Satellite Node`` its traffic is sent to next: a ``Satellite Handover``.
A terminal is linked to several satellites at once, and which of them serves it decides how far
its packets travel before they reach a ``Feeder Station``: a satellite with a station in sight
takes them straight down, and one without takes them over the ``Inter-Satellite Grid`` first.

The policy reads five observables of the engine's view of the terminal (``SimViewSnapshot.extra``),
by satellite node id but the first:

* ``serving_satellite_node_id`` — the satellite that serves the terminal now;
* ``satellite_visible`` — whether the terminal sees each satellite it observes;
* ``satellite_elevation_deg`` — the elevation of each of them above the terminal's horizon;
* ``satellite_feeder_hops`` — for each satellite the terminal is linked to, how many
  ``Inter-Satellite Link`` s its best route to a Feeder Station crosses;
* ``satellite_route_delay_s`` — the time a signal takes over that route.

A satellite is a *candidate* of a terminal when a ``Logical Link`` joins it to the terminal, the
terminal sees it at ``min_elevation_deg`` or above, and it reaches a ``Feeder Station``. The
engine leaves a satellite that reaches none out of the two route observables: it carries nothing
for the terminal. The candidates are ranked by ``(feeder_hops, route_delay_s, -elevation_deg,
satellite_id)`` and the first of them is taken: the satellite whose route to a station crosses
the fewest links, then the one whose route takes the least time, then the one that stands
highest, and between equals the one whose id comes first.

Two guards keep a terminal from being handed back and forth. A terminal is moved to a better
satellite only after it has been with the one serving it for ``min_dwell_s``. And a handover is
decided once: while the engine has not yet applied it, the terminal's view still names the old
satellite, and the policy does not decide again until that satellite is no longer a candidate.

The dwell is waived in one case. When the satellite serving a terminal can no longer serve it —
the terminal no longer sees it, it has sunk below ``min_elevation_deg``, or it reaches no
``Feeder Station`` — and another candidate remains, the terminal is handed to the best of them
at its next decision. A terminal left with no candidate stays where it is: there is nothing to
hand it over to.

A view may also carry a snapshot of the links, ``isl_edges``: a list of directed links, each a
mapping with the fields of :class:`wsim.engine_ref.isl_routing.IslEdge` — ``src_id``, ``dst_id``,
``delay_s``, ``capacity_mbps`` and, optionally, ``link_up``. Where a view carries one, the route
of every candidate is solved over the snapshot by
:func:`wsim.engine_ref.isl_routing.solve_isl_route` and the two route observables are not read.
By ``objective`` ``min_hops`` — the rule of the constellation — a route has the fewest links
and, among those of as many, the least delay; by ``min_delay`` the least delay. The last link
of such a route is the ``Feeder Link`` down to the station and crosses no ``Inter-Satellite
Link``. The routes end at the station ``feeder_station_id`` names or, where none is named, at
each node of the snapshot that its links lead to and none leaves. A dead end of the grid is no
station where it is a satellite the terminal is linked to, and the way from a node to itself is
never read as a route: a satellite reaches no station of its own. A snapshot that is no list of
sound links is refused.

Everything the policy remembers — for each terminal, since when it has been with its satellite
and which handover it is waiting for — is kept in the state it returns, in the way of a
``centralized`` policy. The policy object holds nothing between two batches, reads no clock and
draws no random number.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, TypeGuard

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    SimViewSnapshot,
    StagePlacement,
    sha256_canonical,
)
from wsim.contracts.enums import ExecutionIsolation
from wsim.contracts.protocols import ReadOnlyBlackboard
from wsim.engine_ref.isl_routing import (
    IslEdge,
    IslObjective,
    isl_routing_table,
    solve_isl_route,
)
from wsim.runtime import CENTRALIZED_STATE_KEY

#: ``plugin_id`` of the policy, for the manifest and the plugin registry.
PLUGIN_ID = "plugins_examples.isl_routing_policy"
PLUGIN_VERSION = "1.0.0"
#: The ``Control Stage`` the policy runs in.
STAGE_NAME = "mobility_handover"
#: The ``Control Knob`` the policy writes: the terminal's next hop, the satellite serving it.
NEXT_HOP_KNOB = "routing.next_hop"
#: What the engine writes in ``SimViewSnapshot.extra`` for the five observables the policy reads.
SERVING_OBSERVABLE = "serving_satellite_node_id"
VISIBLE_OBSERVABLE = "satellite_visible"
ELEVATION_OBSERVABLE = "satellite_elevation_deg"
FEEDER_HOPS_OBSERVABLE = "satellite_feeder_hops"
ROUTE_DELAY_OBSERVABLE = "satellite_route_delay_s"
#: What a view may carry besides them: a snapshot of the ``Inter-Satellite Link`` s. It is no
#: observable of the engine's manifest.
SNAPSHOT_OBSERVABLE = "isl_edges"
#: Key of the state under which the policy keeps what it remembers of each terminal.
TERMINALS_KEY = "terminals"

#: How the routes over a snapshot are read: the fewest links and — among routes of as many — the
#: least delay, which is the rule of the constellation; or the least delay.
OBJECTIVES: tuple[IslObjective, ...] = ("min_hops", "min_delay")

DEPENDENCIES: dict[str, Any] = {"requirements": []}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "min_elevation_deg": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 90.0,
            "default": 10.0,
            "description": "The floor on elevation: a satellite is a candidate of a terminal"
            " only while the terminal sees it at or above it, and a satellite serving a terminal"
            " that sinks below it is left.",
        },
        "min_dwell_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 10.0,
            "description": "How long, in seconds, a terminal stays with the satellite serving it"
            " before it is handed to a satellite that ranks better: the guard against going back"
            " and forth. It does not hold a terminal with a satellite that can no longer serve it.",
        },
        "objective": {
            "type": "string",
            "enum": list(OBJECTIVES),
            "default": "min_hops",
            "description": "How the routes over a snapshot of the links are read: the fewest"
            " links and, among routes of as many, the least delay (min_hops); or the least delay"
            " (min_delay). It is read where a view carries a snapshot and nowhere else.",
        },
        "feeder_station_id": {
            "type": "string",
            "minLength": 1,
            "description": "The Feeder Station the routes over a snapshot of the links end at."
            " Where it is omitted, they end at each node of the snapshot its links lead to and"
            " none leaves.",
        },
        "destination_node_id": {
            "type": "string",
            "minLength": 1,
            "description": "The final destination of the traffic the handover redirects. Where"
            " it is omitted, every destination of the terminal is redirected.",
        },
    },
}

#: Key of the routing override that redirects a terminal's traffic to every destination.
EVERY_DESTINATION = "*"
#: The fields of a link of a snapshot, and those every link carries.
_LINK_FIELDS = frozenset({"src_id", "dst_id", "delay_s", "capacity_mbps", "link_up"})
_LINK_REQUIRED = frozenset({"src_id", "dst_id", "delay_s", "capacity_mbps"})
#: Virtual-time tolerance: instants live on a nanosecond grid.
_EPS_S = 1e-9


def _number(
    params: Mapping[str, Any],
    name: str,
    default: float,
    *,
    at_least: float | None = None,
    at_most: float | None = None,
) -> float:
    """A parameter that must be a finite number, no smaller than ``at_least`` and no greater than
    ``at_most`` when given.

    JSON Schema counts ``NaN`` and infinity as numbers, so the policy checks for itself: a time
    that is not a number would never elapse, or would at once.
    """
    value = params.get(name, default)
    bounds = ""
    if at_least is not None and at_most is not None:
        bounds = f" between {at_least:g} and {at_most:g}"
    elif at_least is not None:
        bounds = f" no smaller than {at_least:g}"
    elif at_most is not None:
        bounds = f" no greater than {at_most:g}"
    refused = SchemaValidationError(
        f"parameter '{name}' must be a finite number{bounds}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": name},
    )
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise refused
    if (at_least is not None and value < at_least) or (at_most is not None and value > at_most):
        raise refused
    return float(value)


def _text(params: Mapping[str, Any], name: str) -> str | None:
    """A parameter that is a non-empty string when it is given at all."""
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise SchemaValidationError(
            f"parameter '{name}' must be a non-empty string",
            details={"reason": "invalid_parameter", "parameter": name},
        )
    return value


def _objective(params: Mapping[str, Any]) -> IslObjective:
    value = params.get("objective", OBJECTIVES[0])
    if value == "min_hops":
        return "min_hops"
    if value == "min_delay":
        return "min_delay"
    raise SchemaValidationError(
        f"parameter 'objective' is one of {', '.join(OBJECTIVES)}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": "objective"},
    )


@dataclass(frozen=True)
class _Settings:
    """The parameters of one batch, checked."""

    min_elevation_deg: float
    min_dwell_s: float
    objective: IslObjective
    feeder_station_id: str | None
    destination: str

    @classmethod
    def of(cls, params: Mapping[str, Any]) -> _Settings:
        return cls(
            min_elevation_deg=_number(
                params, "min_elevation_deg", 10.0, at_least=0.0, at_most=90.0
            ),
            min_dwell_s=_number(params, "min_dwell_s", 10.0, at_least=0.0),
            objective=_objective(params),
            feeder_station_id=_text(params, "feeder_station_id"),
            destination=_text(params, "destination_node_id") or EVERY_DESTINATION,
        )


# -----------------------------------------------------------------------------
# What a view says of each satellite
# -----------------------------------------------------------------------------


def _is_node(value: Any) -> bool:
    """Whether ``value`` can be the identifier of a node: a string that is not empty."""
    return isinstance(value, str) and bool(value)


def _is_time(value: Any) -> TypeGuard[float]:
    """Whether ``value`` is a finite time in seconds: a number that is neither negative nor a
    boolean."""
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value >= 0.0
    )


def _levels(values: Any) -> dict[str, float]:
    """The finite numbers of what the view gives by satellite; anything else is left out, so a
    reading that is NaN, infinite or not a number at all is that of a satellite not observed."""
    if not isinstance(values, Mapping):
        return {}
    return {
        satellite: float(value)
        for satellite, value in values.items()
        if _is_node(satellite)
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    }


def _is_a_count(value: Any) -> TypeGuard[int]:
    """Whether ``value`` can count links: a whole number of them, nought or more, and no
    boolean."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _sight_of(view: SimViewSnapshot) -> Mapping[str, Any]:
    """What the view says of whether the terminal sees each satellite."""
    visible = view.extra.get(VISIBLE_OBSERVABLE)
    return visible if isinstance(visible, Mapping) else {}


def _seen_well(
    sight: Mapping[str, Any], elevation: Mapping[str, float], satellite: Any, floor_deg: float
) -> bool:
    """Whether the terminal sees ``satellite`` and it stands at the floor on elevation or above.

    A satellite of which the view gives no elevation stands below the floor.
    """
    return sight.get(satellite) is True and elevation.get(satellite, -math.inf) >= floor_deg


# -----------------------------------------------------------------------------
# The routes to a Feeder Station
# -----------------------------------------------------------------------------


def _by_satellite(values: Any) -> dict[str, Any]:
    """What a mapping of the view gives by satellite, its keys kept to node ids."""
    if not isinstance(values, Mapping):
        return {}
    return {satellite: value for satellite, value in values.items() if _is_node(satellite)}


def _read_routes(view: SimViewSnapshot, wanted: Iterable[str]) -> dict[str, tuple[int, float]]:
    """For each of ``wanted`` that reaches a Feeder Station, as the two route observables of the
    view say: ``(feeder_hops, route_delay_s)``. A satellite one of the two is not read for — it
    is left out, or what stands for it is malformed — reaches none."""
    hops = _by_satellite(view.extra.get(FEEDER_HOPS_OBSERVABLE))
    delays = _by_satellite(view.extra.get(ROUTE_DELAY_OBSERVABLE))
    reached: dict[str, tuple[int, float]] = {}
    for satellite in wanted:
        count = hops.get(satellite)
        delay = delays.get(satellite)
        if _is_a_count(count) and _is_time(delay):
            reached[satellite] = (count, float(delay))
    return reached


def _snapshot(value: Any, objective: IslObjective) -> tuple[IslEdge, ...]:
    """The links of the snapshot a view carries, checked.

    A snapshot that is no list, a link that is no mapping or carries other fields than those of
    an ``IslEdge``, and a link :func:`wsim.engine_ref.isl_routing.solve_isl_route` refuses — an
    identifier that is empty, a delay or a capacity that is negative or not finite — are refused.
    A topology that cannot be read must not pass for one over which no satellite reaches a
    station.
    """
    refused = SchemaValidationError(
        "the snapshot of the Inter-Satellite Links a view carries is no list of sound links",
        details={"reason": "invalid_isl_edges"},
    )
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, (list, tuple)):
        raise refused
    edges: list[IslEdge] = []
    for carried in value:
        if not isinstance(carried, Mapping) or not _LINK_REQUIRED <= set(carried) <= _LINK_FIELDS:
            raise refused
        edges.append(
            IslEdge(
                src_id=carried["src_id"],
                dst_id=carried["dst_id"],
                delay_s=carried["delay_s"],
                capacity_mbps=carried["capacity_mbps"],
                link_up=carried.get("link_up", True),
            )
        )
    try:
        # No destination is asked for: the call is made for the check of every link it makes.
        isl_routing_table(edges, (), objective=objective)
    except ValueError as error:
        raise SchemaValidationError(
            f"the snapshot of the Inter-Satellite Links a view carries is not read: {error}",
            details={"reason": "invalid_isl_edges"},
        ) from error
    return tuple(edges)


def _stations(
    edges: tuple[IslEdge, ...], named: str | None, satellites: frozenset[str]
) -> tuple[str, ...]:
    """The Feeder Stations the routes over a snapshot end at.

    The one named is the station, whatever node it names. Where none is named, every node of the
    snapshot is a station that its links lead to and none leaves — but no satellite: a satellite
    the terminal is linked to is one wherever the links of the snapshot leave it, and one they
    only lead to is a dead end of the grid, not a station on the ground.
    """
    if named is not None:
        return (named,)
    leaving = {edge.src_id for edge in edges}
    return tuple(sorted({edge.dst_id for edge in edges} - leaving - satellites))


def _solved_routes(
    edges: tuple[IslEdge, ...],
    stations: tuple[str, ...],
    wanted: Iterable[str],
    objective: IslObjective,
) -> dict[str, tuple[int, float]]:
    """For each of ``wanted`` that reaches one of ``stations`` over ``edges``, the best of its
    routes there — the one with the fewest links and, among those of as many, the least delay —
    as ``(feeder_hops, route_delay_s)``.

    The last link of a route is the Feeder Link down to the station and is no Inter-Satellite
    Link: of the links a route has, it crosses all but the last. A link that stands down carries
    nothing, and a satellite every route of which needs one reaches no station. Nor does a
    satellite reach a station it is named as: the way from a node to itself crosses no link, and
    is never read as a way down to a station.
    """
    reached: dict[str, tuple[int, float]] = {}
    for satellite in wanted:
        best: tuple[int, float, tuple[str, ...]] | None = None
        for station in stations:
            if station == satellite:
                continue
            route = solve_isl_route(edges, satellite, station, objective=objective)
            if route is None or len(route.hops) < 2:
                continue  # no way to the station, or none that crosses a link down to it
            rank = (len(route.hops), route.total_delay_s, route.hops)
            if best is None or rank < best:
                best = rank
        if best is not None:
            # The route has two nodes at least, so the count of its Inter-Satellite Links is
            # never below nought.
            reached[satellite] = (best[0] - 2, best[1])
    return reached


# -----------------------------------------------------------------------------
# What one terminal is told, and when
# -----------------------------------------------------------------------------


def _remember(memory: dict[str, Any], serving: Any, sim_time_s: float) -> dict[str, Any]:
    """Bring what is known of one terminal up to date with the satellite the engine says serves
    it.

    When the satellite has changed since the terminal was last seen — the handover took effect —
    its dwell starts now and any handover it was waiting for is behind it.
    """
    if not _is_node(serving):
        memory["pending"] = None
        return memory
    if memory.get("satellite") != serving:
        memory["satellite"] = serving
        memory["since_s"] = sim_time_s
        memory["pending"] = None
    return memory


def _routes(
    view: SimViewSnapshot,
    settings: _Settings,
    wanted: Iterable[str],
    satellites: frozenset[str],
) -> dict[str, tuple[int, float]]:
    """For each of ``wanted`` that reaches a Feeder Station, ``(feeder_hops, route_delay_s)``:
    how many ``Inter-Satellite Link`` s its best route to a station crosses, and the time a signal
    takes over it.

    Where the view carries a snapshot of the links, the routes are solved over it and the two
    route observables are not read; where it carries none, they are read. ``satellites`` are the
    satellites the terminal is linked to; where no station is named, none of them is read as one.
    """
    carried = view.extra.get(SNAPSHOT_OBSERVABLE)
    if carried is None:
        return _read_routes(view, wanted)
    edges = _snapshot(carried, settings.objective)
    stations = _stations(edges, settings.feeder_station_id, satellites)
    return _solved_routes(edges, stations, wanted, settings.objective)


def _why_not(
    sight: Mapping[str, Any],
    elevation: Mapping[str, float],
    linked: frozenset[str],
    serving: str,
    settings: _Settings,
) -> str:
    """What keeps ``serving`` from serving the terminal any longer."""
    if sight.get(serving) is not True:
        return "is no longer visible"
    if elevation.get(serving, -math.inf) < settings.min_elevation_deg:
        return f"has sunk below {settings.min_elevation_deg:g} degrees"
    if serving not in linked:
        return "is no longer linked to the terminal"
    return "reaches no Feeder Station"


def _decide(
    view: SimViewSnapshot,
    memory: dict[str, Any],
    *,
    sim_time_s: float,
    settings: _Settings,
) -> tuple[str, str] | None:
    """``(satellite, reason)`` to hand the terminal over to, or ``None`` to leave it where it
    is."""
    serving = view.extra[SERVING_OBSERVABLE]
    if not _is_node(serving):
        return None  # the terminal is served by no satellite: there is nothing to hand over
    elevation = _levels(view.extra.get(ELEVATION_OBSERVABLE))
    sight = _sight_of(view)
    linked = frozenset(satellite for satellite in view.active_neighbors if _is_node(satellite))
    # A candidate is linked to the terminal, seen by it, above the floor, and reaches a station.
    wanted = [
        satellite
        for satellite in sorted(linked)
        if _seen_well(sight, elevation, satellite, settings.min_elevation_deg)
    ]
    routes = _routes(view, settings, wanted, linked)
    candidates = sorted(routes)
    # A handover still waited for is behind the terminal once the satellite it named is no longer
    # one it can be handed over to. Left standing, it would pass for a handover the engine has
    # not applied yet when that satellite can serve it again, and the terminal would never be
    # handed to it.
    if memory.get("pending") is not None and memory["pending"] not in candidates:
        memory["pending"] = None
    if not candidates or memory.get("pending") is not None:
        return None  # nothing to hand the terminal to, or already decided and not yet applied

    def rank(satellite: str) -> tuple[int, float, float, str]:
        feeder_hops, route_delay_s = routes[satellite]
        return (feeder_hops, route_delay_s, -elevation[satellite], satellite)

    best = min(candidates, key=rank)
    if serving not in routes:
        return best, (
            f"serving satellite {serving}"
            f" {_why_not(sight, elevation, linked, serving, settings)}:"
            f" handed over to {best} at once"
        )
    if rank(best) >= rank(serving):
        return None  # no candidate ranks before the satellite serving the terminal
    stayed_for_s = sim_time_s - float(memory.get("since_s", sim_time_s))
    if stayed_for_s < settings.min_dwell_s - _EPS_S:
        return None  # the terminal has not been with its satellite for the least dwell
    return best, (
        f"satellite {best} ranks before serving satellite {serving}:"
        f" {routes[best][0]} Inter-Satellite Links to a Feeder Station against"
        f" {routes[serving][0]}, and a route of {routes[best][1] * 1000.0:.0f} ms against"
        f" {routes[serving][1] * 1000.0:.0f} ms. Handed over after {stayed_for_s:.1f} s"
        f" with {serving}"
    )


class IslRoutingPolicy:
    """Hands a terminal from one satellite to another by the route each satellite has to a
    ``Feeder Station``, with a floor on elevation and a least dwell. See the module docstring."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, target_rngs  # the policy reads the engine's views, nothing else
        settings = _Settings.of(params)

        state = dict(target_states.get(CENTRALIZED_STATE_KEY, {}))
        terminals: dict[str, Any] = dict(state.get(TERMINALS_KEY, {}))
        actions: dict[str, ControlAction] = {}
        for target_id in sorted(target_views):
            if not target_id.startswith("node:"):
                continue  # a Radio Interface's view: the handover is decided for the node
            node_id = target_id[len("node:") :]
            view = target_views[target_id]
            if SERVING_OBSERVABLE not in view.extra:
                continue  # a node that observes no satellite is handed over to none
            memory: dict[str, Any] = dict(terminals.get(node_id, {}))
            memory = _remember(memory, view.extra[SERVING_OBSERVABLE], sim_time_s)
            decision = _decide(view, memory, sim_time_s=sim_time_s, settings=settings)
            terminals[node_id] = memory
            if decision is None:
                continue
            satellite, reason = decision
            memory["pending"] = satellite
            actions[target_id] = ControlAction(
                target_id=target_id,
                knob_writes={
                    NEXT_HOP_KNOB: {
                        "dst_node_id": settings.destination,
                        "next_hop_node_id": satellite,
                        "reason": reason,
                    }
                },
                reason=reason,
            )
        state[TERMINALS_KEY] = terminals
        state["handovers_decided"] = int(state.get("handovers_decided", 0)) + len(actions)
        state["last_decision_at_s"] = sim_time_s
        return actions, {CENTRALIZED_STATE_KEY: state}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed decision keeps every terminal with its satellite: change nothing."""
        del sim_time_s, target_ids, reason
        return {}


def isl_routing_policy_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the policy is registered and locked into a
    ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{PLUGIN_ID}:IslRoutingPolicy",
        dependencies_lock_hash=sha256_canonical(DEPENDENCIES),
        config_schema=CONFIG_SCHEMA,
        requires_observables=(
            SERVING_OBSERVABLE,
            VISIBLE_OBSERVABLE,
            ELEVATION_OBSERVABLE,
            FEEDER_HOPS_OBSERVABLE,
            ROUTE_DELAY_OBSERVABLE,
        ),
        requires_knobs=(NEXT_HOP_KNOB,),
        isolation=ExecutionIsolation.IN_PROCESS,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name=STAGE_NAME),
        writes_knobs=(NEXT_HOP_KNOB,),
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEPENDENCIES",
    "ELEVATION_OBSERVABLE",
    "EVERY_DESTINATION",
    "FEEDER_HOPS_OBSERVABLE",
    "NEXT_HOP_KNOB",
    "OBJECTIVES",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "ROUTE_DELAY_OBSERVABLE",
    "SERVING_OBSERVABLE",
    "SNAPSHOT_OBSERVABLE",
    "STAGE_NAME",
    "TERMINALS_KEY",
    "VISIBLE_OBSERVABLE",
    "IslRoutingPolicy",
    "isl_routing_policy_manifest",
]
