"""``ControlPolicyPlugin``: 3GPP Event A3 — the neighbour becomes better than the serving cell.

``HandoverA3Policy`` runs in the ``mobility_handover`` stage and hands terminals from one ``Serving
Base Station`` to another. For every terminal in its ``Control Scope`` it reads two observables of
the engine's view of it (``SimViewSnapshot.extra``):

* ``serving_node_id`` — the station that serves the terminal now;
* ``neighbor_rsrp_dbm`` — what the terminal hears of every ``Base Station`` around it.

Event A3 (3GPP TS 38.331) is *the neighbour becomes offset better than the serving cell*: the
policy acts on a terminal when some neighbour it is linked to, and that is worth joining
(``min_target_rsrp_dbm``), is heard more than ``hysteresis_db`` stronger than its serving station,
without interruption, for ``time_to_trigger_s`` — and the terminal has been with its station for at
least ``min_time_of_stay_s``, so that a terminal shuttleing along a cell edge is not handed back
and forth. It then writes ``routing.next_hop`` on the terminal, naming the best such neighbour as
the next hop of the terminal's traffic, which the engine applies at the next frame boundary; the
engine records the change of serving station as a ``Cell Handover``.

The time to trigger and the time of stay are waived in one case: when the serving station has gone
silent — it is switched off or in outage, so the terminal no longer hears it — the terminal is
handed to its best neighbour at the next decision.

Two rules keep the policy exact. A handover is decided once: while the engine has not yet applied
it, the terminal's view still names the old station, and the policy does not decide again. And a
neighbour is a target only if a ``Logical Link`` joins it to the terminal, because the next hop
must be a neighbour the terminal can actually send to.

Two more keep it right where the stations are gateways that forward for each other over a peer
backhaul. A gateway or a relay in the ``Control Scope`` is left alone: both are ``Base Stations``,
and neither is ever handed over as a terminal is. A scope that holds every node makes this policy
the writer of the gateways' routing too, and a next hop written on two gateways that forward for
each other sends a packet back and forth between them. And a terminal is handed over only to
another node that is a ``Base Station``: to a gateway or a relay of which the scope holds a view,
never to a terminal beside it and never to itself.

A handover the policy is waiting for is behind it once the station it named can no longer be
handed over to, because it went silent or was unlinked. The next handover is then decided afresh:
a terminal whose serving station and chosen station went silent in turn is handed on to the next
gateway at once, and never left waiting for one that is gone.

Everything the policy remembers — for each terminal, when Event A3 first held, since when it has
been with its station, and which handover it is waiting for — is kept in the state it returns, in
the way of a ``centralized`` policy. The policy object holds nothing between two batches, reads no
clock and draws no random number.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    NodeRole,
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
PLUGIN_ID = "plugins_examples.handover_a3"
PLUGIN_VERSION = "1.0.0"
#: The ``Control Stage`` the policy runs in.
STAGE_NAME = "mobility_handover"
#: The ``Control Knob`` a handover writes: the terminal's next hop towards its destination.
NEXT_HOP_KNOB = "routing.next_hop"
#: What the engine writes in ``SimViewSnapshot.extra`` for the two observables the policy reads.
SERVING_OBSERVABLE = "serving_node_id"
NEIGHBORS_OBSERVABLE = "neighbor_rsrp_dbm"

DEPENDENCIES = {"requirements": ["numpy>=2.0"]}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hysteresis_db": {
            "type": "number",
            "default": 3.0,
            "description": "How much stronger, in dB, a neighbour must be heard than the serving"
            " station before Event A3 is said to hold.",
        },
        "time_to_trigger_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 1.0,
            "description": "How long, in seconds, Event A3 must hold without interruption before"
            " the terminal is handed over.",
        },
        "min_time_of_stay_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 1.0,
            "description": "How long, in seconds, a terminal stays with its new station before it"
            " can be handed on again: the guard against ping-pong.",
        },
        "min_target_rsrp_dbm": {
            "type": "number",
            "default": -120.0,
            "description": "A neighbour heard more weakly than this, in dBm, is never a target.",
        },
        "destination_node_id": {
            "type": "string",
            "minLength": 1,
            "description": "The final destination of the traffic the handover redirects. When it is"
            " omitted and exactly one gateway is in the scope, that gateway is the destination;"
            " otherwise every destination of the terminal is redirected.",
        },
    },
}

#: Key of the routing override that redirects a terminal's traffic to every destination.
EVERY_DESTINATION = "*"
#: Roles of the nodes that forward a packet between their ``Radio Interface``s, and are on the
#: ground the roles of a ``Base Station``. A node of either role is never handed over; a terminal
#: is handed over to a node of either role alone.
_FORWARDING_ROLES = (NodeRole.GATEWAY, NodeRole.RELAY)
#: Virtual-time tolerance: instants live on a nanosecond grid.
_EPS_S = 1e-9


def _number(
    params: Mapping[str, Any], name: str, default: float, *, at_least: float | None = None
) -> float:
    """A parameter that must be a finite number, and no smaller than ``at_least`` when given.

    JSON Schema counts ``NaN`` and infinity as numbers and no range contains ``NaN``, so the
    policy checks for itself: a threshold that is not a number would decide nothing.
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


class HandoverA3Policy:
    """Event A3: hands a terminal to the neighbour that has been better than its serving station
    for long enough. See the module docstring."""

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
        hysteresis_db = _number(params, "hysteresis_db", 3.0)
        time_to_trigger_s = _number(params, "time_to_trigger_s", 1.0, at_least=0.0)
        min_time_of_stay_s = _number(params, "min_time_of_stay_s", 1.0, at_least=0.0)
        min_target_rsrp_dbm = _number(params, "min_target_rsrp_dbm", -120.0)
        destination = _destination(params, target_views)

        state = dict(target_states.get(CENTRALIZED_STATE_KEY, {}))
        terminals: dict[str, Any] = dict(state.get("terminals", {}))
        actions: dict[str, ControlAction] = {}
        for target_id in sorted(target_views):
            if not target_id.startswith("node:"):
                continue  # a Radio Interface's view: the handover is decided for the node
            node_id = target_id[len("node:") :]
            view = target_views[target_id]
            if _is_forwarding_node(view):
                continue  # a gateway or a relay forwards: it is never handed over as a terminal is
            if SERVING_OBSERVABLE not in view.extra or NEIGHBORS_OBSERVABLE not in view.extra:
                continue  # not a view that says what the node hears: an interface, or many nodes
            memory = _remember(
                dict(terminals.get(node_id, {})),
                view.extra[SERVING_OBSERVABLE],
                sim_time_s,
            )
            decision = _decide(
                view,
                memory,
                node_id=node_id,
                target_views=target_views,
                sim_time_s=sim_time_s,
                hysteresis_db=hysteresis_db,
                time_to_trigger_s=time_to_trigger_s,
                min_time_of_stay_s=min_time_of_stay_s,
                min_target_rsrp_dbm=min_target_rsrp_dbm,
            )
            terminals[node_id] = memory
            if decision is None:
                continue
            station, reason = decision
            memory["pending"] = station
            actions[target_id] = ControlAction(
                target_id=target_id,
                knob_writes={
                    NEXT_HOP_KNOB: {
                        "dst_node_id": destination,
                        "next_hop_node_id": station,
                        "reason": reason,
                    }
                },
                reason=reason,
            )
        state["terminals"] = terminals
        state["handovers_decided"] = int(state.get("handovers_decided", 0)) + len(actions)
        state["last_decision_at_s"] = sim_time_s
        return actions, {CENTRALIZED_STATE_KEY: state}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed decision keeps every terminal with its station: change nothing."""
        del sim_time_s, target_ids, reason
        return {}


def _destination(params: Mapping[str, Any], target_views: Mapping[str, SimViewSnapshot]) -> str:
    """The ``dst_node_id`` of the handover's routing override.

    A named ``destination_node_id`` is used as given. Without one, a lone gateway in the scope is
    where the terminals' traffic is bound; otherwise every destination is redirected. Gateways
    that are peers, each serving the same terminals, are never that lone one: with two or more in
    the scope a terminal's traffic follows the gateway that serves it, whichever it is.
    """
    given = params.get("destination_node_id")
    if given is not None:
        if not isinstance(given, str) or not given:
            raise SchemaValidationError(
                "parameter 'destination_node_id' must be a non-empty string",
                details={"reason": "invalid_parameter", "parameter": "destination_node_id"},
            )
        return given
    gateways = sorted(
        target_id[len("node:") :]
        for target_id, view in target_views.items()
        if target_id.startswith("node:") and "gateway" in view.extra.get("roles", ())
    )
    return gateways[0] if len(gateways) == 1 else EVERY_DESTINATION


def _remember(memory: dict[str, Any], serving: str | None, sim_time_s: float) -> dict[str, Any]:
    """Bring what is known of one terminal up to date with the station the engine says serves it.

    When the station has changed since the terminal was last seen — the handover took effect —
    its time of stay starts now and any handover it was waiting for is behind it.
    """
    if serving is None:
        memory["a3_since_s"] = None
        memory["pending"] = None
        return memory
    if memory.get("station") != serving:
        memory["station"] = serving
        memory["since_s"] = sim_time_s
        memory["a3_since_s"] = None
        memory["pending"] = None
    return memory


def _is_forwarding_node(view: SimViewSnapshot) -> bool:
    """``True`` when the node of ``view`` is a ``GATEWAY`` or a ``RELAY``: a node that forwards a
    packet between its ``Radio Interface``s, and is never handed over as a terminal is."""
    roles = view.extra.get("roles", ())
    return any(role in _FORWARDING_ROLES for role in roles)


def _is_base_station(target_views: Mapping[str, SimViewSnapshot], station: str) -> bool:
    """Whether ``station`` is a node a terminal may be handed over to.

    On the ground a ``Base Station`` is a gateway or a relay, and the view of ``station`` in the
    scope says which the node is: one of any other role, a terminal beside the first for
    instance, is never a target. A station of which the scope holds no view, or a view that does
    not say what the node is, is taken for a base station, as it is in a scope that holds the
    terminals alone.
    """
    view = target_views.get(f"node:{station}")
    if view is None or not view.extra.get("roles"):
        return True  # the scope says nothing of what the node is
    return _is_forwarding_node(view)


def _decide(
    view: SimViewSnapshot,
    memory: dict[str, Any],
    *,
    node_id: str,
    target_views: Mapping[str, SimViewSnapshot],
    sim_time_s: float,
    hysteresis_db: float,
    time_to_trigger_s: float,
    min_time_of_stay_s: float,
    min_target_rsrp_dbm: float,
) -> tuple[str, str] | None:
    """``(station, reason)`` to hand the terminal ``node_id`` over to, or ``None`` to leave it
    where it is."""
    serving = view.extra[SERVING_OBSERVABLE]
    heard: Mapping[str, Any] = view.extra[NEIGHBORS_OBSERVABLE]
    if serving is None:
        return None  # the terminal is served by no station: there is nothing to hand over
    linked = set(view.active_neighbors)
    candidates = [
        station
        for station, value in heard.items()
        if station != serving
        and station != node_id
        and station in linked
        and _is_base_station(target_views, station)
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
        and float(value) >= min_target_rsrp_dbm
    ]
    # A handover still waited for is behind the terminal once the station it named is no longer
    # one it can be handed over to — it went silent, or was unlinked. Left standing, it would
    # pass for a handover the engine has not applied yet when that station is heard again, and
    # the terminal would never be handed to it.
    if memory.get("pending") is not None and memory["pending"] not in candidates:
        memory["pending"] = None
    if not candidates:
        memory["a3_since_s"] = None
        return None
    # The best neighbour: the loudest, and the one whose id comes first among equals.
    best = min(
        candidates,
        key=lambda station: (-(_level_dbm(heard, station) or 0.0), station),
    )
    serving_level = _level_dbm(heard, serving)
    if serving_level is None:
        return best, f"serving station {serving} is silent: handed over to {best} at once"
    best_level = _level_dbm(heard, best)
    assert best_level is not None  # a candidate is a neighbour the view gives a level for
    if best_level < serving_level + hysteresis_db - _EPS_S:
        memory["a3_since_s"] = None  # Event A3 does not hold: its time starts over when it does
        return None
    if memory.get("a3_since_s") is None:
        memory["a3_since_s"] = sim_time_s
    held_for_s = sim_time_s - float(memory["a3_since_s"])
    stayed_for_s = sim_time_s - float(memory.get("since_s", sim_time_s))
    if held_for_s < time_to_trigger_s - _EPS_S:
        return None
    if stayed_for_s < min_time_of_stay_s - _EPS_S:
        return None  # ping-pong guard: the terminal has not been with its station long enough
    if memory.get("pending") == best:
        return None  # already decided, and the engine has not applied it yet
    return best, (
        f"event A3: neighbour {best} at {best_level:.1f} dBm is"
        f" {best_level - serving_level:.1f} dB stronger than serving station"
        f" {serving} and has been for {held_for_s:.1f} s"
    )


def _level_dbm(heard: Mapping[str, Any], station: str) -> float | None:
    """The level a station is heard at, in dBm; ``None`` when the view gives no finite number
    for it, so that a level that is NaN or infinite is that of a station not heard."""
    value = heard.get(station)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def handover_a3_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the A3 handover policy is registered and locked into a
    ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{PLUGIN_ID}:HandoverA3Policy",
        dependencies_lock_hash=sha256_canonical(DEPENDENCIES),
        config_schema=CONFIG_SCHEMA,
        requires_observables=(SERVING_OBSERVABLE, NEIGHBORS_OBSERVABLE),
        requires_knobs=(NEXT_HOP_KNOB,),
        isolation=ExecutionIsolation.IN_PROCESS,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name=STAGE_NAME),
        writes_knobs=(NEXT_HOP_KNOB,),
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEPENDENCIES",
    "EVERY_DESTINATION",
    "HandoverA3Policy",
    "NEIGHBORS_OBSERVABLE",
    "NEXT_HOP_KNOB",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "SERVING_OBSERVABLE",
    "STAGE_NAME",
    "handover_a3_manifest",
]
