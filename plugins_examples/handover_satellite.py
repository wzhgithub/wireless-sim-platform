"""``ControlPolicyPlugin``: the handover between satellites (ADR-0015, "Beams"; Q32).

``SatelliteHandoverPolicy`` runs in the ``satellite_handover`` stage and moves a ``Terminal
Node``'s service from one ``Satellite Node`` to another: a ``Satellite Handover``. For every
terminal in its ``Control Scope`` it reads four observables of the engine's view of it
(``SimViewSnapshot.extra``), each by satellite node id:

* ``serving_satellite_node_id`` — the satellite that serves the terminal now;
* ``satellite_rx_power_dbm`` — the power the terminal receives on the downlink from each satellite
  whose beams hold it, under the channel and the link budget of the constellation's band;
* ``satellite_elevation_deg`` — the elevation of each satellite the terminal observes;
* ``satellite_visible`` — whether each stands at or above the constellation's minimum elevation,
  with the Earth not between them;

and the satellites a ``Logical Link`` joins it to (``active_neighbors``), which are the only ones
it can be handed to, since the next hop of its traffic must be a neighbour it can send to.

A satellite is a *target* of a terminal when it is linked to the terminal, visible, at or above
``min_elevation_deg`` and reaching the terminal — the terminal receives its power, so it stands in
one of the satellite's beams. The rules are the owner's answer to Q32:

* A target is worth joining when the terminal receives it ``hysteresis_db`` stronger than the
  satellite serving it. The terminal is handed over when that has held without interruption for
  ``time_to_trigger_s``, and it has been with its satellite for at least ``min_time_of_stay_s``,
  so that a terminal between two satellites that reach it almost alike is not handed back and
  forth. With ``prefer_higher_satellite`` a target must also stand higher than the satellite
  serving the terminal — the option keeps a terminal from being handed down to a satellite that
  stands lower, at a longer range and more easily blocked — and the highest target is chosen;
  otherwise the strongest is.
* When the satellite serving a terminal can no longer serve it — its beams have swept past the
  terminal, it has set, or it has sunk below ``min_elevation_deg`` — and a target reaches the
  terminal, the terminal is handed to the best target at its next decision. It does not wait: a
  satellite's beams move with it and cover about a hundred kilometres about the point beneath it,
  so a terminal is held by one satellite's beams for some twenty seconds of a pass and by the next
  satellite's after them. That passage is the ``Satellite Handover`` of a constellation whose beams
  move, and waiting would leave the terminal without service from a satellite that reaches it.
* A terminal that no satellite reaches any longer stays where it is: there is nothing to hand it
  over to, and the seconds it spends without service are the run's measures to count.

A change of beam under one satellite is not the policy's: it follows the terminal's place beneath
the moving beams, is a ``Cell Handover``, and the engine counts it apart.

Two rules keep the policy exact. A handover is decided once: while the engine has not yet applied
it, the terminal's view still names the old satellite, and the policy does not decide again,
whatever the targets do meanwhile. And a satellite is a target only if a ``Logical Link`` joins it
to the terminal.

Everything the policy remembers — for each terminal, since when it has been with its satellite,
when a target first stood above it, and which handover it is waiting for — is kept in the state it
returns, in the way of a ``centralized`` policy. The policy object holds nothing between two
batches, reads no clock and draws no random number.

The numbers have defaults and a scenario may change them: they are to be found by experiment, as
the owner said.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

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
PLUGIN_ID = "plugins_examples.handover_satellite"
PLUGIN_VERSION = "1.0.0"
#: The ``Control Stage`` the policy runs in, apart from ``mobility_handover``, where the policy that
#: hands a terminal between stations on the ground runs.
STAGE_NAME = "satellite_handover"
#: The ``Control Knob`` a handover writes: the terminal's next hop towards its destination.
NEXT_HOP_KNOB = "routing.next_hop"
#: What the engine writes in ``SimViewSnapshot.extra`` for the four observables the policy reads.
SERVING_OBSERVABLE = "serving_satellite_node_id"
POWER_OBSERVABLE = "satellite_rx_power_dbm"
ELEVATION_OBSERVABLE = "satellite_elevation_deg"
VISIBLE_OBSERVABLE = "satellite_visible"

DEPENDENCIES: dict[str, Any] = {"requirements": []}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hysteresis_db": {
            "type": "number",
            "default": 3.0,
            "description": "How much stronger, in dB, the terminal must receive a satellite than"
            " the satellite serving it before the terminal is handed over to it.",
        },
        "time_to_trigger_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 1.0,
            "description": "How long, in seconds, a satellite must be received stronger than the"
            " serving one by the hysteresis, without interruption, before the terminal is handed"
            " over to it.",
        },
        "min_time_of_stay_s": {
            "type": "number",
            "minimum": 0.0,
            "default": 10.0,
            "description": "How long, in seconds, a terminal stays with the satellite it has"
            " joined before it can be handed on again by received power: the guard against going"
            " back and forth. It does not hold a terminal with a satellite that no longer reaches"
            " it.",
        },
        "min_elevation_deg": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 90.0,
            "default": 10.0,
            "description": "The floor on elevation: a satellite is a target only while it stands"
            " at or above it, and a satellite serving a terminal that sinks below it is left.",
        },
        "prefer_higher_satellite": {
            "type": "boolean",
            "default": False,
            "description": "With the option set, the policy hands a terminal only to a satellite"
            " that stands higher than the one serving it, and prefers the highest.",
        },
        "destination_node_id": {
            "type": "string",
            "minLength": 1,
            "description": "The final destination of the traffic the handover redirects. When it"
            " is omitted, every destination of the terminal is redirected.",
        },
    },
}

#: Key of the routing override that redirects a terminal's traffic to every destination.
EVERY_DESTINATION = "*"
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

    JSON Schema counts ``NaN`` and infinity as numbers, so the policy checks for itself: a
    threshold that is not a number would decide nothing.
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
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise refused
    if not math.isfinite(value):
        raise refused
    if (at_least is not None and value < at_least) or (at_most is not None and value > at_most):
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


def _text(params: Mapping[str, Any], name: str) -> str | None:
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise SchemaValidationError(
            f"parameter '{name}' must be a non-empty string",
            details={"reason": "invalid_parameter", "parameter": name},
        )
    return value


class _Settings:
    """The parameters of one batch, checked."""

    def __init__(self, params: Mapping[str, Any]) -> None:
        self.hysteresis_db = _number(params, "hysteresis_db", 3.0)
        self.time_to_trigger_s = _number(params, "time_to_trigger_s", 1.0, at_least=0.0)
        self.min_time_of_stay_s = _number(params, "min_time_of_stay_s", 10.0, at_least=0.0)
        self.min_elevation_deg = _number(
            params, "min_elevation_deg", 10.0, at_least=0.0, at_most=90.0
        )
        self.prefer_higher_satellite = _flag(params, "prefer_higher_satellite", False)
        self.destination = _text(params, "destination_node_id") or EVERY_DESTINATION


class SatelliteHandoverPolicy:
    """Hands a terminal from one satellite to another by received power, with a floor on elevation,
    a hysteresis, a time to trigger and a least time of stay. See the module docstring."""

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
        settings = _Settings(params)

        state = dict(target_states.get(CENTRALIZED_STATE_KEY, {}))
        terminals: dict[str, Any] = dict(state.get("terminals", {}))
        actions: dict[str, ControlAction] = {}
        for target_id in sorted(target_views):
            if not target_id.startswith("node:"):
                continue  # a Radio Interface's view: the handover is decided for the node
            node_id = target_id[len("node:") :]
            view = target_views[target_id]
            if not all(name in view.extra for name in _OBSERVED):
                continue  # not a view of a node that observes satellites: a node on the ground
            memory = _remember(
                dict(terminals.get(node_id, {})), view.extra[SERVING_OBSERVABLE], sim_time_s
            )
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
        state["terminals"] = terminals
        state["handovers_decided"] = int(state.get("handovers_decided", 0)) + len(actions)
        state["last_decision_at_s"] = sim_time_s
        return actions, {CENTRALIZED_STATE_KEY: state}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed decision keeps every terminal with its satellite: change nothing."""
        del sim_time_s, target_ids, reason
        return {}


#: The observables a view must carry for the policy to decide for its node.
_OBSERVED = (SERVING_OBSERVABLE, POWER_OBSERVABLE, ELEVATION_OBSERVABLE, VISIBLE_OBSERVABLE)


def _remember(memory: dict[str, Any], serving: str | None, sim_time_s: float) -> dict[str, Any]:
    """Bring what is known of one terminal up to date with the satellite the engine says serves it.

    When the satellite has changed since the terminal was last seen — the handover took effect —
    its time of stay starts now and any handover it was waiting for is behind it.
    """
    if serving is None:
        memory["condition_since_s"] = None
        memory["pending"] = None
        return memory
    if memory.get("satellite") != serving:
        memory["satellite"] = serving
        memory["since_s"] = sim_time_s
        memory["condition_since_s"] = None
        memory["pending"] = None
    return memory


def _levels(values: Any) -> dict[str, float]:
    """The finite numbers of what the view gives by satellite; anything else is left out, so a
    level that is NaN or infinite is that of a satellite not received."""
    if not isinstance(values, Mapping):
        return {}
    return {
        str(satellite): float(value)
        for satellite, value in values.items()
        if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    }


def _decide(
    view: SimViewSnapshot,
    memory: dict[str, Any],
    *,
    sim_time_s: float,
    settings: _Settings,
) -> tuple[str, str] | None:
    """``(satellite, reason)`` to hand the terminal over to, or ``None`` to leave it where it is."""
    serving = view.extra[SERVING_OBSERVABLE]
    if not isinstance(serving, str) or not serving:
        memory["condition_since_s"] = None
        return None  # the terminal is served by no satellite: there is nothing to hand over
    power = _levels(view.extra[POWER_OBSERVABLE])
    elevation = _levels(view.extra[ELEVATION_OBSERVABLE])
    visible = view.extra[VISIBLE_OBSERVABLE]
    sight: Mapping[str, Any] = visible if isinstance(visible, Mapping) else {}
    linked = set(view.active_neighbors)

    def reaches(satellite: str) -> bool:
        """Whether the terminal can be served by ``satellite``: it is visible, above the floor on
        elevation, and the terminal receives its power."""
        return (
            satellite in power
            and sight.get(satellite) is True
            and elevation.get(satellite, -math.inf) >= settings.min_elevation_deg
        )

    targets = [
        satellite
        for satellite in sorted(power)
        if satellite != serving and satellite in linked and reaches(satellite)
    ]
    if not targets:
        memory["condition_since_s"] = None
        return None
    if memory.get("pending") is not None:
        return None  # already decided, and the engine has not applied it yet

    serving_elevation = elevation.get(serving, -math.inf)
    if settings.prefer_higher_satellite:

        def rank(satellite: str) -> tuple[float, float, str]:
            return (-elevation[satellite], -power[satellite], satellite)

    else:

        def rank(satellite: str) -> tuple[float, float, str]:
            return (-power[satellite], -elevation[satellite], satellite)

    best_now = min(targets, key=rank)
    if not reaches(serving):
        return best_now, (
            f"serving satellite {serving} no longer reaches the terminal:"
            f" handed over to {best_now} at once"
        )
    serving_power = power[serving]
    above = [
        satellite
        for satellite in targets
        if power[satellite] >= serving_power + settings.hysteresis_db - _EPS_S
        and (
            not settings.prefer_higher_satellite
            or elevation[satellite] > serving_elevation + _EPS_S
        )
    ]
    if not above:
        memory["condition_since_s"] = None  # the condition does not hold: its time starts over
        return None
    if memory.get("condition_since_s") is None:
        memory["condition_since_s"] = sim_time_s
    held_for_s = sim_time_s - float(memory["condition_since_s"])
    stayed_for_s = sim_time_s - float(memory.get("since_s", sim_time_s))
    if held_for_s < settings.time_to_trigger_s - _EPS_S:
        return None  # not before the time to trigger has passed
    if stayed_for_s < settings.min_time_of_stay_s - _EPS_S:
        return None  # the terminal has not been with its satellite long enough
    best = min(above, key=rank)
    return best, (
        f"received {power[best] - serving_power:.1f} dB above serving satellite {serving}"
        f" for {held_for_s:.1f} s: handed over to {best}"
    )


def satellite_handover_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the satellite handover policy is registered and locked
    into a ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{PLUGIN_ID}:SatelliteHandoverPolicy",
        dependencies_lock_hash=sha256_canonical(DEPENDENCIES),
        config_schema=CONFIG_SCHEMA,
        requires_observables=_OBSERVED,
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
    "ELEVATION_OBSERVABLE",
    "NEXT_HOP_KNOB",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "POWER_OBSERVABLE",
    "SERVING_OBSERVABLE",
    "STAGE_NAME",
    "SatelliteHandoverPolicy",
    "VISIBLE_OBSERVABLE",
    "satellite_handover_manifest",
]
