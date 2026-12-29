"""``ControlPolicyPlugin``: dynamic routing for a tactical MANET towards one destination.

``ManetRoutingPolicy`` runs in the ``mobility_handover`` stage and names, for every node of its
``Control Scope``, the neighbour the packets of that node for one destination are sent to next.
A MANET has no station to hand a node over to: every node may forward for the others, and a node
out of range of its destination is reached over its neighbours. The policy reads what a node
hears of the nodes around it in the engine's view of it (``SimViewSnapshot.extra``):

* ``neighbor_rsrp_dbm`` — the reference-signal power, in dBm, of every node the node hears, by
  node id;
* ``node_online`` — whether the node is online, where the view says so (the engine's own word
  for it, ``node_enabled``, is read the same way);
* ``neighbor_link_up`` — whether the link from the node to each of its neighbours stands, where
  the view says so.

The last two are often absent: a view that carries neither is read by what the node hears alone.

From the views of one batch the policy builds the connectivity graph: a link leads from a node
to every neighbour it hears at ``min_link_rsrp_dbm`` or more, that is linked to it where the view
names the node's links, whose link stands and whose far end is online. A link heard below the
floor is no part of the graph, so it is never taken, however much it would shorten a route; a
link heard exactly at the floor is taken. With ``symmetric_links`` a link is taken only when
each of its two nodes hears the other above the floor. A reading that is malformed — a level
that is not a finite number, a key that is no node id — is passed over.

Over the graph the policy finds the best route of every node to the ``destination_node_id``. By
``min_hops`` it is the route with the fewest hops and, among those of as many, the one whose
weakest link is the strongest; by ``max_min_rsrp`` those two change places. A tie between routes
that are equal in both is broken by the identifiers along the path, read from the node towards
the destination: the smallest is taken. A destination that is not named is a lone gateway of the
scope; where the scope holds none, or several, the parameters are refused.

The next hop of a node is written when it changes, and then only. A node with no route is given
one at once. A node whose next hop can no longer carry its traffic is rerouted at once: the link
to it fell below the floor or went down, the neighbour went offline, or it no longer comes
nearer the destination than the node itself. A node whose route stands is moved to a better one
only when the better one has lasted ``hysteresis_s`` without a break and the node has kept its
own for ``min_route_hold_s``: the guard against a node being sent back and forth between two
routes. A node that can no longer reach the destination has its override cleared, and the
engine routes the packets of that node by its own rule from there.

Every next hop leads to a node that comes nearer the destination than the node itself does, in
the order the search settles the nodes in. Following the next hops from any node therefore
arrives at the destination and never comes back to a node it has left, whatever each node still
owes of the time a route is kept.

The route is written as a ``routing.next_hop`` override for the destination alone: the packets
of a node for any other destination are routed as the engine routes them.

Everything the policy remembers — for each node, its next hop, since when it has held it, and
which better route it is waiting for — is kept in the state it returns, in the way of a
``centralized`` policy. The policy object holds nothing between two batches, reads no clock and
draws no random number.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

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
from wsim.runtime import CENTRALIZED_STATE_KEY

#: ``plugin_id`` of the policy, for the manifest and the plugin registry.
PLUGIN_ID = "plugins_examples.manet_routing"
PLUGIN_VERSION = "1.0.0"
#: The ``Control Stage`` the policy runs in.
STAGE_NAME = "mobility_handover"
#: The ``Control Knob`` the policy writes: a node's next hop towards the destination.
NEXT_HOP_KNOB = "routing.next_hop"
#: What the engine writes in ``SimViewSnapshot.extra`` for what a node hears of the nodes around it.
NEIGHBORS_OBSERVABLE = "neighbor_rsrp_dbm"
#: Whether a node is online: the key of a view that says it, and the engine's own key for it. A
#: view that carries either key as ``false`` speaks of a node that is offline.
ONLINE_OBSERVABLES = ("node_online", "node_enabled")
#: Whether the link from a node to each of its neighbours stands, where a view says it.
LINK_UP_OBSERVABLE = "neighbor_link_up"
#: Key of the state under which the policy keeps what it remembers of each node's route.
ROUTES_KEY = "routes"

#: What a route is chosen for: the fewest hops and — among routes of as many — the strongest
#: weakest link; or the strongest weakest link and — among those as strong — the fewest hops.
Objective = Literal["min_hops", "max_min_rsrp"]
#: The two objectives, by name.
OBJECTIVES: tuple[Objective, ...] = ("min_hops", "max_min_rsrp")

DEPENDENCIES: dict[str, Any] = {"requirements": []}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "min_link_rsrp_dbm": {
            "type": "number",
            "default": -105.0,
            "description": "The floor on a link, in dBm: one a node hears below is no part of"
            " the graph and is never taken; one heard exactly at it is.",
        },
        "objective": {
            "type": "string",
            "enum": list(OBJECTIVES),
            "default": "min_hops",
            "description": "What a route is chosen for: the fewest hops and, among routes of as"
            " many, the strongest weakest link (min_hops); or the strongest weakest link and,"
            " among those as strong, the fewest hops (max_min_rsrp). A tie is broken by the"
            " identifiers along the path.",
        },
        "hysteresis_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 1.0,
            "description": "How long, in seconds, a better route must stay better, without a"
            " break, before a node whose route still stands is moved to it.",
        },
        "min_route_hold_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 5.0,
            "description": "How long, in seconds, a node keeps a route that still stands before"
            " it may be moved to a better one: the guard against going back and forth. It does"
            " not hold a node to a next hop that can no longer carry its traffic.",
        },
        "symmetric_links": {
            "type": "boolean",
            "default": False,
            "description": "With the option set, a link is taken only when each of its two nodes"
            " hears the other above the floor: one heard on one side alone is not.",
        },
        "destination_node_id": {
            "type": "string",
            "minLength": 1,
            "description": "The destination every route leads to. When it is omitted and"
            " exactly one gateway is in the scope, that gateway is the destination; otherwise"
            " the parameters are refused.",
        },
    },
}

#: Virtual-time tolerance: instants live on a nanosecond grid.
_EPS_S = 1e-9


def _number(
    params: Mapping[str, Any], name: str, default: float, *, at_least: float | None = None
) -> float:
    """A parameter that must be a finite number, and no smaller than ``at_least`` when given.

    JSON Schema counts ``NaN`` and infinity as numbers, so the policy checks for itself: a time
    that is not a number would never elapse, or would at once.
    """
    value = params.get(name, default)
    refused = SchemaValidationError(
        f"parameter '{name}' must be a finite number"
        + (f" no smaller than {at_least:g}" if at_least is not None else "")
        + f", found {value!r}",
        details={"reason": "invalid_parameter", "parameter": name},
    )
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise refused
    if not math.isfinite(value) or (at_least is not None and value < at_least):
        raise refused
    return float(value)


def _flag(params: Mapping[str, Any], name: str, default: bool) -> bool:
    value = params.get(name, default)
    if not isinstance(value, bool):
        raise SchemaValidationError(
            f"parameter '{name}' must be true or false, found {value!r}",
            details={"reason": "invalid_parameter", "parameter": name},
        )
    return value


def _objective(params: Mapping[str, Any]) -> Objective:
    value = params.get("objective", OBJECTIVES[0])
    if value == "min_hops":
        return "min_hops"
    if value == "max_min_rsrp":
        return "max_min_rsrp"
    raise SchemaValidationError(
        f"parameter 'objective' is one of {', '.join(OBJECTIVES)}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": "objective"},
    )


def _destination(params: Mapping[str, Any], nodes: Mapping[str, SimViewSnapshot]) -> str:
    """The node every route leads to.

    A named ``destination_node_id`` is used as given. Without one, a lone gateway in the scope is
    where the routes end; a scope that holds no gateway, or several, leaves the choice open, and
    the parameters are refused rather than a destination guessed at.
    """
    given = params.get("destination_node_id")
    refused = SchemaValidationError(
        "parameter 'destination_node_id' must be a non-empty string naming the node every route"
        " leads to",
        details={"reason": "invalid_parameter", "parameter": "destination_node_id"},
    )
    if given is not None:
        if not isinstance(given, str) or not given:
            raise refused
        return given
    gateways = sorted(
        node_id for node_id, view in nodes.items() if "gateway" in view.extra.get("roles", ())
    )
    if len(gateways) == 1:
        return gateways[0]
    raise SchemaValidationError(
        "parameter 'destination_node_id' names the node every route leads to: the scope holds"
        + (" no gateway to choose for it" if not gateways else f" {len(gateways)} gateways")
        + ", so none can be chosen for it",
        details={"reason": "invalid_parameter", "parameter": "destination_node_id"},
    )


@dataclass(frozen=True)
class _Settings:
    """The parameters of one batch, checked, and the destination every route leads to."""

    min_link_rsrp_dbm: float
    objective: Objective
    hysteresis_s: float
    min_route_hold_s: float
    symmetric_links: bool
    destination: str

    @classmethod
    def of(cls, params: Mapping[str, Any], nodes: Mapping[str, SimViewSnapshot]) -> _Settings:
        return cls(
            min_link_rsrp_dbm=_number(params, "min_link_rsrp_dbm", -105.0),
            objective=_objective(params),
            hysteresis_s=_number(params, "hysteresis_s", 1.0, at_least=0.0),
            min_route_hold_s=_number(params, "min_route_hold_s", 5.0, at_least=0.0),
            symmetric_links=_flag(params, "symmetric_links", False),
            destination=_destination(params, nodes),
        )


# -----------------------------------------------------------------------------
# The graph and the routes
# -----------------------------------------------------------------------------


def _is_online(view: SimViewSnapshot) -> bool:
    """``True`` unless the view says of its node that it is offline, under either key."""
    return all(view.extra.get(name) is not False for name in ONLINE_OBSERVABLES)


def _edges(
    nodes: Mapping[str, SimViewSnapshot], offline: frozenset[str], settings: _Settings
) -> dict[str, dict[str, float]]:
    """The connectivity graph of one batch: for every node that is online, the neighbours it
    takes a link to and the level it hears each of them at, in dBm.

    A link leads from a node to a neighbour it hears at the floor or above, that is not offline,
    that is linked to the node where the view names the node's links, and whose link stands where
    the view says of it. A reading that is malformed says nothing and is passed over. Each link
    is read from one sample alone, so the order the views and the samples come in counts for
    nothing.

    With ``symmetric_links`` a link is kept only when the node it leads to takes one back.
    """
    edges: dict[str, dict[str, float]] = {}
    min_link_rsrp_dbm = settings.min_link_rsrp_dbm
    for node_id, view in nodes.items():
        if node_id in offline:
            continue  # an offline node hears nothing and is heard by nobody
        heard = view.extra.get(NEIGHBORS_OBSERVABLE)
        if not isinstance(heard, Mapping):
            continue  # no table of what the node hears: the node hears nothing here
        linked = tuple(view.active_neighbors)
        standing = view.extra.get(LINK_UP_OBSERVABLE)
        link_up: Mapping[str, Any] = standing if isinstance(standing, Mapping) else {}
        taken: dict[str, float] = {}
        for neighbour, rsrp_dbm in heard.items():
            if not _is_node(neighbour) or neighbour == node_id or neighbour in offline:
                continue
            if linked and neighbour not in linked:
                continue  # no Logical Link joins the node to it: a packet sent there comes back
            if link_up.get(neighbour) is False:
                continue
            if isinstance(rsrp_dbm, bool) or not isinstance(rsrp_dbm, (int, float)):
                continue
            if not math.isfinite(rsrp_dbm):
                continue
            if rsrp_dbm < min_link_rsrp_dbm:
                continue
            taken[neighbour] = float(rsrp_dbm)
        if taken:
            edges[node_id] = taken
    if not settings.symmetric_links:
        return edges
    heard_on_both_sides = {
        source: {
            target: level for target, level in taken.items() if source in edges.get(target, {})
        }
        for source, taken in edges.items()
    }
    return {source: taken for source, taken in heard_on_both_sides.items() if taken}


def _is_node(value: Any) -> bool:
    """Whether ``value`` can be the identifier of a node: a string that is not empty."""
    return isinstance(value, str) and bool(value)


def _paths(
    edges: Mapping[str, Mapping[str, float]], destination: str, objective: Objective
) -> dict[str, tuple[str, ...]]:
    """The best route of every node that reaches ``destination`` over ``edges``: its path, the
    node first and ``destination`` last, by ``objective``.

    The nodes are returned in the order the search settles them in, ``destination`` first: by
    the rank the objective gives their best routes. The next hop on the best route of a node is
    a node that was settled before it.

    The search starts at ``destination`` and walks the links backwards, so that one pass gives
    every node's route there. A label is ``(hops, weakest, path)``: the count of links, the
    weakest link of the path negated — so that the stronger always reads the smaller — and the
    identifiers along the path from the node towards ``destination``. By ``max_min_rsrp`` the
    first two change places. The label of a path sorts before that of the same path with one
    more link at its start, whatever the objective: one link more, a weakest link no stronger,
    and a path that reads after the one it begins with.

    By ``min_hops`` the first label settled for a node is its best, and the node is settled
    once. The best route of a node begins with the best route of its next hop, so nothing is
    lost by reading no other route of that next hop onwards.

    By ``max_min_rsrp`` that no longer holds. The best route of a node may begin with a route of
    its next hop that is not that node's best — wider but longer, and the better start once the
    link into it is the weakest of the three. So a node is read on under every label of its own
    that no other label of it beats: one with a weakest link no stronger and no fewer links
    beats it. Its first label is still its best. Labels are taken in order, and the label of a
    route is put forward when the node after it on the route is read on under the label of the
    rest of that route, or under one that beats it and gives this route a label no larger.
    """
    backwards: dict[str, dict[str, float]] = {}
    for source, taken in edges.items():
        for target, rsrp_dbm in taken.items():
            backwards.setdefault(target, {})[source] = rsrp_dbm
    few_first = objective == "min_hops"
    settled: dict[str, tuple[str, ...]] = {}
    # By max_min_rsrp, the (weakest link negated, hops) a node has been read on under.
    read_on: dict[str, list[tuple[float, float]]] = {}
    # The first label is the destination's own: no link, and a weakest link that none can beat.
    own = (0.0, -math.inf) if few_first else (-math.inf, 0.0)
    heap: list[tuple[float, float, tuple[str, ...]]] = [(*own, (destination,))]
    while heap:
        first, second, path = heapq.heappop(heap)
        hops, weakest = (first, second) if few_first else (second, first)
        node = path[0]
        if few_first and node in settled:
            continue
        if not few_first:
            read = read_on.setdefault(node, [])
            if any(weaker <= weakest and fewer <= hops for weaker, fewer in read):
                continue  # the node was read on under a label that beats this one
            read.append((weakest, hops))
        settled.setdefault(node, path)
        for source, rsrp_dbm in backwards.get(node, {}).items():
            if source in path or (few_first and source in settled):
                continue  # no route passes through a node twice
            onwards = max(weakest, -rsrp_dbm)
            further = (hops + 1.0, onwards) if few_first else (onwards, hops + 1.0)
            heapq.heappush(heap, (*further, (source, *path)))
    return settled


# -----------------------------------------------------------------------------
# What one node is told, and when
# -----------------------------------------------------------------------------


def _is_taken(
    edges: Mapping[str, Mapping[str, float]],
    nearer: Mapping[str, int],
    node_id: str,
    hop: Any,
) -> bool:
    """Whether the route of ``node_id`` still stands on its next hop ``hop``: ``hop`` is a
    neighbour whose link from the node is taken, and it comes nearer the destination than the
    node itself does.

    The second is what keeps the next hops free of loops. Each one leads from a node to one that
    the search settled earlier, so following them from any node goes forward through that order
    and comes to the destination, which was settled first.
    """
    if not isinstance(hop, str) or hop not in edges.get(node_id, {}):
        return False
    return nearer.get(hop, len(nearer)) < nearer[node_id]


def _why_left(
    view: SimViewSnapshot,
    edges: Mapping[str, Mapping[str, float]],
    offline: frozenset[str],
    node_id: str,
    hop: str,
    settings: _Settings,
) -> str:
    """What keeps ``node_id`` from sending to its next hop ``hop`` any longer."""
    if hop in offline:
        return f"next hop {hop} went offline"
    standing = view.extra.get(LINK_UP_OBSERVABLE)
    if isinstance(standing, Mapping) and standing.get(hop) is False:
        return f"the link to next hop {hop} is down"
    if hop not in edges.get(node_id, {}):
        return f"next hop {hop} is no longer heard at {settings.min_link_rsrp_dbm:g} dBm or above"
    return f"next hop {hop} no longer leads towards {settings.destination}"


def _no_route() -> dict[str, Any]:
    """What is remembered of a node that holds no route."""
    return {"next_hop": None, "since_s": None, "candidate": None, "candidate_since_s": None}


def _override(node_id: str, destination: str, next_hop: str | None, reason: str) -> ControlAction:
    """A write of the next hop of ``node_id`` towards ``destination`` — ``None`` clears it."""
    return ControlAction(
        target_id=f"node:{node_id}",
        knob_writes={
            NEXT_HOP_KNOB: {
                "dst_node_id": destination,
                "next_hop_node_id": next_hop,
                "reason": reason,
            }
        },
        reason=reason,
    )


class ManetRoutingPolicy:
    """Names the next hop of every node of a MANET towards one destination, over the links each
    node hears above the floor. See the module docstring."""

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
        # A Radio Interface's view says nothing of a node: the routes are decided for nodes.
        nodes = {
            target_id[len("node:") :]: view
            for target_id, view in sorted(target_views.items())
            if target_id.startswith("node:")
        }
        settings = _Settings.of(params, nodes)
        offline = frozenset(node_id for node_id, view in nodes.items() if not _is_online(view))
        edges = _edges(nodes, offline, settings)
        paths = _paths(edges, settings.destination, settings.objective)
        nearer = {node_id: place for place, node_id in enumerate(paths)}

        state = dict(target_states.get(CENTRALIZED_STATE_KEY, {}))
        routes: dict[str, Any] = dict(state.get(ROUTES_KEY, {}))
        actions: dict[str, ControlAction] = {}
        for node_id, view in nodes.items():
            if node_id == settings.destination:
                continue  # the destination is where the routes end: it holds none
            memory: dict[str, Any] = dict(routes.get(node_id, {}))
            hop = memory.get("next_hop")
            path = paths.get(node_id)
            if path is None:
                if hop is not None:
                    # The node reaches the destination no longer: from here the engine routes
                    # its packets by its own rule.
                    reason = (
                        f"{node_id} can no longer reach {settings.destination}:"
                        " its route is cleared"
                    )
                    actions[f"node:{node_id}"] = _override(
                        node_id, settings.destination, None, reason
                    )
                routes[node_id] = _no_route()
                continue
            best = path[1]
            if hop is not None and _is_taken(edges, nearer, node_id, hop):
                if best == hop:
                    memory.update(candidate=None, candidate_since_s=None)
                    routes[node_id] = memory
                    continue  # the route the node holds is the best one: nothing is written
                if memory.get("candidate") != best:
                    # A better route is waited for from the decision at which it was first seen.
                    memory.update(candidate=best, candidate_since_s=sim_time_s)
                since_s = memory.get("since_s")
                kept_for_s = 0.0 if since_s is None else sim_time_s - float(since_s)
                better_for_s = sim_time_s - float(memory["candidate_since_s"])
                if (
                    kept_for_s < settings.min_route_hold_s - _EPS_S
                    or better_for_s < settings.hysteresis_s - _EPS_S
                ):
                    routes[node_id] = memory
                    continue  # a better route, but one of the two guards has not run out
                reason = (
                    f"the route to {settings.destination} through {best} has been better than"
                    f" the one through {hop} for {better_for_s:.1f} s, and the node has kept"
                    f" its route for {kept_for_s:.1f} s: rerouted"
                )
            elif hop is None:
                links = "one link" if len(path) == 2 else f"{len(path) - 1} links"
                reason = f"routed to {settings.destination} over {links} through {best}"
            else:
                reason = (
                    f"{_why_left(view, edges, offline, node_id, hop, settings)}: rerouted to"
                    f" {settings.destination} through {best} at once"
                )
            memory.update(next_hop=best, since_s=sim_time_s, candidate=None, candidate_since_s=None)
            routes[node_id] = memory
            actions[f"node:{node_id}"] = _override(node_id, settings.destination, best, reason)
        state[ROUTES_KEY] = routes
        state["routes_changed"] = int(state.get("routes_changed", 0)) + len(actions)
        state["last_decision_at_s"] = sim_time_s
        return actions, {CENTRALIZED_STATE_KEY: state}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed decision keeps every node on the route it holds: change nothing."""
        del sim_time_s, target_ids, reason
        return {}


def manet_routing_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the MANET routing policy is registered and locked into
    a ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{PLUGIN_ID}:ManetRoutingPolicy",
        dependencies_lock_hash=sha256_canonical(DEPENDENCIES),
        config_schema=CONFIG_SCHEMA,
        requires_observables=(NEIGHBORS_OBSERVABLE,),
        requires_knobs=(NEXT_HOP_KNOB,),
        isolation=ExecutionIsolation.IN_PROCESS,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name=STAGE_NAME),
        writes_knobs=(NEXT_HOP_KNOB,),
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEPENDENCIES",
    "LINK_UP_OBSERVABLE",
    "NEIGHBORS_OBSERVABLE",
    "NEXT_HOP_KNOB",
    "OBJECTIVES",
    "ONLINE_OBSERVABLES",
    "Objective",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "ROUTES_KEY",
    "STAGE_NAME",
    "ManetRoutingPolicy",
    "manet_routing_manifest",
]
