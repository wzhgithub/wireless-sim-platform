"""A live edit of a twin session: what it changes, how a run takes it up, and what it may not touch.

A user edits a scene while it plays — switches a base station, changes a transmitting power, moves
a terminal, raises a wall — and the edit takes effect from the moment it is made. Three things
happen to the scene, and this module holds the rules of each.

**What the edit changes.** :func:`apply_live_edit` writes the patches of an edit into the session's
scene and, where the edit is to the place itself, into a new version of its venue. A switch made at
one moment is a timed action of the scene's timeline from then on; a parameter is a parameter of
the scenario from the start.

**How a run takes the edit up.** The exact answer is a run of the edited scene, and it need not be
a run from the beginning. A checkpoint of the run already made can be taken up again — but only by
a run of the very same plan, as the engine refuses a checkpoint of another. So an edit is of one of
two kinds:

* a *runtime* edit changes nothing until its moment: a station switched, a jammer started, a
  transmitting power set. A run takes it up from the checkpoint of the run it edits that is nearest
  before the edit, and applies the change at the edit's moment as a control knob commit
  (:class:`KnobScheduleHook`). The plan does not change.
* a *layout* edit changes the scene from its first instant: a terminal moved, a wall raised, a
  route redrawn, a flow's rate changed. Nothing before it is as it was, and the run starts at the
  beginning with a new plan.

**What it may not touch.** What belongs to a ``Live Site`` is read and never changed. The boundary
of the site is in the venue's ``SiteBoundaryConfig`` and nowhere else, and :func:`locked_violations`
names every patch of an edit that would change a locked thing.

Nothing here computes a simulation outcome, and nothing here reads a clock or draws a random
number: an edit applied to a scene gives the same scene every time.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from wsim.compiler import expand_control_scope, validate_against_schema
from wsim.contracts import (
    ControlKnobSpec,
    ControlReplayEntry,
    EngineCapabilityManifest,
    ScenarioSpec,
    ScheduledKnobCommit,
    SiteBoundaryConfig,
    TimelineAction,
    TwinSceneBundle,
    TwinVenue,
    VenueObstacle,
    VenueRoute,
    sha256_canonical,
)
from wsim.contracts.enums import KnobTargetLevel
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.models import ControlAction
from wsim.contracts.protocols import ControlStepHook, SimulationEngineAdapter
from wsim.contracts.twin import LiveEditPatch
from wsim.twin.estimator import nodes_in_service, route_waypoints

TimelineActionKind = Literal["move", "station_switch", "interference", "sample"]

__all__ = [
    "RUNTIME_EDIT_FIELDS",
    "EditApplied",
    "KnobScheduleHook",
    "apply_live_edit",
    "is_runtime_edit",
    "live_site_state",
    "locked_violations",
    "refuse_locked_scene",
    "runtime_commits",
    "separate_profile",
]


# ---------------------------------------------------------------------------
# What an edit may change, and how
# ---------------------------------------------------------------------------

#: The fields of each target a live edit can set. Those of a node's service, a Radio Interface's
#: transmitter and a jammer take effect at the edit's moment in a run resumed from a checkpoint;
#: the others change the scene from its first instant.
RUNTIME_EDIT_FIELDS: dict[tuple[str, str], str] = {
    ("node", "enabled"): "node.enabled",
    ("radio_interface", "tx_power_dbm"): "radio.tx_power_dbm",
    ("radio_interface", "band_center_hz"): "radio.center_freq_hz",
    ("radio_interface", "pointing_az_deg"): "antenna.pointing_az_deg",
    ("radio_interface", "prb_scheduler"): "mac.prb_scheduler",
    ("jammer", "enabled"): "jammer.enabled",
}

#: Fields of each target that change the scene from its first instant.
LAYOUT_EDIT_FIELDS: dict[str, frozenset[str]] = {
    "node": frozenset({"position_m", "route_id", "speed_mps"}),
    "radio_interface": frozenset({"bandwidth_hz"}),
    "traffic_flow": frozenset({"rate_pps", "packet_size_bytes", "mcs", "start_s", "stop_s"}),
    "obstacle": frozenset({"position_m", "size_m", "attenuation_db", "height_m", "name"}),
    "route": frozenset({"waypoints_m", "closed_loop", "default_speed_mps"}),
}


def is_runtime_edit(patch: LiveEditPatch) -> bool:
    """Whether ``patch`` changes nothing until the moment of its edit.

    Only a patch that *sets* a runtime field is one: adding or removing a thing changes the scene
    from its first instant.
    """
    return patch.op == "set" and (patch.target_kind, patch.field) in RUNTIME_EDIT_FIELDS


@dataclass(frozen=True)
class EditApplied:
    """A scene and a venue after an edit was written into them."""

    scene: TwinSceneBundle
    venue: TwinVenue
    venue_changed: bool
    """Whether the edit changed the place, so that the venue is a new version of it."""


def apply_live_edit(
    scene: TwinSceneBundle,
    venue: TwinVenue,
    patches: Sequence[LiveEditPatch],
    *,
    edit_seq: int,
    edit_time_s: float,
    next_venue_version: Callable[[TwinVenue], str] | None = None,
) -> EditApplied:
    """Write ``patches`` into ``scene`` and ``venue``, as the edit ``edit_seq`` made at
    ``edit_time_s``.

    A patch that sets a field sets it where the thing it names is kept: a node's position and a
    flow's rate in the scenario, a body or a route in the venue. A patch that adds or removes a
    thing adds or removes it. A switch — a station or a jammer turned on or off — is a timed action
    of the scene's timeline from the moment of the edit on, and the scene it leaves still runs from
    the beginning as it did.

    A patch naming a thing the scene or the venue does not hold, or a field the thing has no use
    for, or a value the field cannot take, is refused with :class:`SchemaValidationError` (400).

    When the edit changes the venue, the venue returned is a new version of it;
    ``next_venue_version`` says what to call that version.
    """
    if not patches:
        raise SchemaValidationError(
            "an edit changes at least one thing", details={"reason": "empty_edit"}
        )
    scenario = scene.scenario
    timeline = list(scene.timeline_actions)
    obstacles = {obstacle.obstacle_id: obstacle for obstacle in venue.obstacles}
    routes = {route.route_id: route for route in venue.routes}
    venue_changed = False
    for patch in patches:
        target = patch.target_id
        if patch.target_kind == "node":
            if target not in scenario.nodes:
                raise _no_such("node", target)
            if patch.op == "set" and patch.field == "route_id":
                if str(patch.value) not in routes:
                    raise _no_such("route", str(patch.value))
                scenario = _follow_route(scenario, target, routes[str(patch.value)])
            elif patch.op == "set" and patch.field == "enabled":
                timeline.append(
                    _action(
                        f"edit-{edit_seq}-{target}",
                        "station_switch",
                        edit_time_s,
                        target,
                        {"on": _on(patch)},
                    )
                )
            else:
                scenario = _edit_node(scenario, patch)
        elif patch.target_kind == "radio_interface":
            scenario = _edit_interface(scenario, patch)
        elif patch.target_kind == "traffic_flow":
            scenario = _edit_flow(scenario, patch)
        elif patch.target_kind == "jammer":
            scenario, action = _edit_jammer(scenario, patch, edit_time_s, edit_seq)
            if action is not None:
                timeline.append(action)
        elif patch.target_kind == "obstacle":
            obstacles, changed = _edit_obstacle(obstacles, patch)
            venue_changed = venue_changed or changed
        elif patch.target_kind == "route":
            routes, changed = _edit_route(routes, patch)
            venue_changed = venue_changed or changed
        else:  # pragma: no cover - the contract names the six kinds and refuses any other
            raise _no_such("target_kind", str(patch.target_kind))
    edited = _validated(
        TwinSceneBundle,
        {
            **scene.model_dump(mode="python"),
            "timeline_actions": timeline,
            "scenario": scenario.model_dump(mode="python"),
        },
        None,
        "the edited scene",
    )
    if venue_changed:
        version = (next_venue_version or _patched_version)(venue)
        edited = edited.model_copy(
            update={
                "venue": edited.venue.model_copy(update={"version": version, "sha256": "0" * 64})
            }
        )
        venue = _validated(
            TwinVenue,
            {
                **venue.model_dump(mode="python"),
                "version": version,
                "obstacles": tuple(obstacles[key] for key in sorted(obstacles)),
                "routes": tuple(routes[key] for key in sorted(routes)),
            },
            None,
            "the edited venue",
        )
    return EditApplied(edited, venue, venue_changed)


def _action(
    action_id: str, kind: TimelineActionKind, at_s: float, target_id: str, params: Mapping[str, Any]
) -> TimelineAction:
    return TimelineAction(
        action_id=action_id,
        kind=kind,
        at_s=at_s,
        target_id=target_id,
        params=dict(params),
    )


def _on(patch: LiveEditPatch) -> bool:
    if not isinstance(patch.value, bool):
        raise _bad(patch, "is a switch: true or false")
    return patch.value


def _validated[Model: BaseModel](
    model: type[Model], data: Any, patch: LiveEditPatch | None, what: str = "the edit"
) -> Model:
    """Read ``data`` as ``model``; what the model refuses is a 400 that names the edit.

    The data is written by an edit whose patch comes from a client, so a field the model
    cannot hold is the client's mistake to be told about — not a failure of the gateway.
    """
    try:
        return model.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        named = f"the edit of {patch.target_kind} {patch.target_id!r}" if patch else what
        raise SchemaValidationError(
            f"{named} cannot be made: {where or 'the document'} {first['msg']}",
            details={"reason": "invalid_edit", "field": where, "message": first["msg"]},
        ) from error


def _no_such(thing: str, name: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"the scene has no {thing} named {name!r}",
        details={"reason": "unknown_target", "target": name},
    )


def _bad(patch: LiveEditPatch, what: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"the edit of {patch.target_kind} {patch.target_id!r} cannot set {patch.field!r}: {what}",
        details={
            "reason": "invalid_edit",
            "target_kind": patch.target_kind,
            "target_id": patch.target_id,
            "field": patch.field,
        },
    )


def _edit_node(scenario: ScenarioSpec, patch: LiveEditPatch) -> ScenarioSpec:
    """A node edited: where it stands, or how fast it walks its route."""
    node_id = patch.target_id
    if node_id not in scenario.nodes:
        raise _no_such("node", node_id)
    if patch.op != "set" or patch.field not in LAYOUT_EDIT_FIELDS["node"]:
        raise _bad(patch, "a node's position_m, route_id or speed_mps can be set")
    data = scenario.model_dump(mode="python")
    if patch.field == "position_m":
        data["nodes"][node_id]["position_m"] = _position(patch)
    else:
        # A node that follows a route walks it at its own speed, on a profile of its own.
        _number(patch, at_least=0.0)
        profile = data["node_profiles"][separate_profile(data, node_id)]
        if profile["mobility"]["type"] != "mob.waypoints.v1":
            raise _bad(patch, "only a node that follows a route has a speed of its own")
        profile["mobility"]["params"]["speed_mps"] = patch.value
    return _validated(ScenarioSpec, data, patch)


def separate_profile(data: dict[str, Any], node_id: str) -> str:
    """Give ``node_id`` a profile of its own, a copy of the one it shares; return its id.

    An edit to one node must not reach another that was given the same profile.
    """
    nodes = data["nodes"]
    profiles = data["node_profiles"]
    shared_id = nodes[node_id]["profile_id"]
    own_id = f"{shared_id}#{node_id}"
    if own_id not in profiles:
        # A copy of everything the profile holds. Its Radio Interfaces are changed in place by an
        # edit; a copy that still shared them with the profile it came from would change them for
        # every node left on that profile — a locked station of the venue's Live Site among them.
        profiles[own_id] = deepcopy({**profiles[shared_id], "profile_id": own_id})
    nodes[node_id]["profile_id"] = own_id
    return own_id


def _edit_interface(scenario: ScenarioSpec, patch: LiveEditPatch) -> ScenarioSpec:
    """A Radio Interface edited: the fields of its transmitter and its band."""
    node_id, _, interface_id = patch.target_id.partition("/")
    if node_id not in scenario.nodes or not interface_id:
        raise SchemaValidationError(
            "a Radio Interface is named as '<node_id>/<interface_id>'",
            details={"reason": "unknown_target", "target": patch.target_id},
        )
    allowed = {
        field for kind, field in RUNTIME_EDIT_FIELDS if kind == "radio_interface"
    } | LAYOUT_EDIT_FIELDS["radio_interface"]
    if patch.op != "set" or patch.field not in allowed:
        raise _bad(patch, f"a Radio Interface's {', '.join(sorted(allowed))} can be set")
    if patch.field in {"band_center_hz", "bandwidth_hz"}:
        _number(patch, above=0.0)
    elif patch.field in {"tx_power_dbm", "pointing_az_deg"}:
        _number(patch)
    data = scenario.model_dump(mode="python")
    profile_id = separate_profile(data, node_id)
    interface = next(
        (
            item
            for item in data["node_profiles"][profile_id]["interfaces"]
            if item["interface_id"] == interface_id
        ),
        None,
    )
    if interface is None:
        raise _no_such("Radio Interface", patch.target_id)
    if patch.field == "prb_scheduler":
        if interface["protocol_stack"]["type"] not in {"mac.prb_ofdma.v1", "mac.ul_grant.v1"}:
            raise _bad(
                patch,
                "only an interface scheduled by mac.prb_ofdma.v1 or mac.ul_grant.v1 has a PRB"
                " scheduler",
            )
        interface["protocol_stack"]["params"]["scheduler"] = str(patch.value)
    elif patch.field == "pointing_az_deg":
        # Where an antenna looks is a parameter of the antenna's own model, not of the
        # Radio Interface; only an antenna with a direction can be pointed.
        antenna = interface["antenna"]
        if antenna["type"] != "ant.directional.v1":
            raise _bad(
                patch,
                f"point an antenna: this interface has {antenna['type']}, which has no"
                " direction to point",
            )
        antenna.setdefault("params", {})["pointing_az_deg"] = float(patch.value)
    else:
        interface[patch.field] = patch.value
    return _validated(ScenarioSpec, data, patch)


def _edit_flow(scenario: ScenarioSpec, patch: LiveEditPatch) -> ScenarioSpec:
    """A traffic flow edited: how much it offers, and when."""
    if patch.target_id not in scenario.traffic_flows:
        raise _no_such("traffic flow", patch.target_id)
    if patch.op != "set" or patch.field not in LAYOUT_EDIT_FIELDS["traffic_flow"]:
        raise _bad(patch, "a flow's rate_pps, packet_size_bytes, mcs, start_s or stop_s can be set")
    data = scenario.model_dump(mode="python")
    flow = data["traffic_flows"][patch.target_id]
    if patch.field in {"rate_pps"}:
        _number(patch, above=0.0)
        flow["model"]["params"]["rate_pps"] = patch.value
    elif patch.field in {"start_s", "stop_s"}:
        _number(patch, at_least=0.0)
        flow[patch.field] = patch.value
    else:
        flow[patch.field] = patch.value
    return _validated(ScenarioSpec, data, patch)


def _edit_jammer(
    scenario: ScenarioSpec, patch: LiveEditPatch, edit_time_s: float, edit_seq: int
) -> tuple[ScenarioSpec, Any]:
    """A jammer edited: whether it emits from the edit's moment on."""
    jammer_id = patch.target_id
    if jammer_id not in scenario.jammers:
        raise _no_such("jammer", jammer_id)
    if patch.op != "set" or patch.field != "enabled":
        raise _bad(patch, "a jammer's enabled can be set")
    jammer = scenario.jammers[jammer_id]
    if edit_time_s < jammer.start_s or (jammer.stop_s is not None and edit_time_s >= jammer.stop_s):
        raise SchemaValidationError(
            f"jammer {jammer_id!r} does not emit at {edit_time_s:g} s, so it cannot be switched"
            " then",
            details={"reason": "jammer_not_emitting", "jammer_id": jammer_id},
        )
    action = _action(
        f"edit-{edit_seq}-{jammer_id}",
        "interference",
        edit_time_s,
        jammer.node_id,
        {"jammer_id": jammer_id, "on": _on(patch)},
    )
    return scenario, action


def _edit_obstacle(
    obstacles: dict[str, VenueObstacle], patch: LiveEditPatch
) -> tuple[dict[str, VenueObstacle], bool]:
    """A body of the venue added, removed or changed."""
    if patch.op == "add":
        document = patch.value if isinstance(patch.value, Mapping) else None
        if document is None:
            raise _bad(patch, "adding an obstacle gives the obstacle in 'value'")
        obstacle = _validated(VenueObstacle, dict(document), patch)
        if obstacle.obstacle_id in obstacles:
            raise SchemaValidationError(
                f"the venue already holds an obstacle named {obstacle.obstacle_id!r}",
                details={"reason": "duplicate_obstacle", "obstacle_id": obstacle.obstacle_id},
            )
        return {**obstacles, obstacle.obstacle_id: obstacle}, True
    if patch.target_id not in obstacles:
        raise _no_such("obstacle", patch.target_id)
    current = obstacles[patch.target_id]
    if patch.op == "remove":
        return {key: item for key, item in obstacles.items() if key != patch.target_id}, True
    if patch.field not in LAYOUT_EDIT_FIELDS["obstacle"]:
        raise _bad(
            patch, "an obstacle's position_m, size_m, attenuation_db, height_m or name can be set"
        )
    data = current.model_dump(mode="python")
    if patch.field == "height_m":
        _number(patch, above=0.0)
        size = list(data["size_m"])
        size[2] = float(patch.value)
        data["size_m"] = size
    elif patch.field == "attenuation_db":
        _number(patch, at_least=0.0)
        data["attenuation_db"] = float(patch.value)
    elif patch.field == "position_m":
        data["position_m"] = _position(patch)
    elif patch.field == "size_m":
        if not isinstance(patch.value, Sequence | Mapping) or len(patch.value) != 3:
            raise _bad(patch, "size_m is three extents in metres")
        data["size_m"] = [float(_finite(value, patch)) for value in patch.value]
    else:
        data["name"] = str(patch.value)
    return {**obstacles, patch.target_id: _validated(VenueObstacle, data, patch)}, True


def _edit_route(
    routes: dict[str, VenueRoute], patch: LiveEditPatch
) -> tuple[dict[str, VenueRoute], bool]:
    """A route of the venue changed or added."""
    if patch.op == "add":
        document = patch.value if isinstance(patch.value, Mapping) else None
        if document is None:
            raise _bad(patch, "adding a route gives the route in 'value'")
        route = _validated(VenueRoute, dict(document), patch)
        return {**routes, route.route_id: route}, True
    if patch.target_id not in routes:
        raise _no_such("route", patch.target_id)
    data = routes[patch.target_id].model_dump(mode="python")
    if patch.op == "remove":
        return {key: item for key, item in routes.items() if key != patch.target_id}, True
    if patch.field == "waypoints_m":
        points = patch.value
        if not isinstance(points, Sequence) or isinstance(points, str) or len(points) < 2:
            raise _bad(patch, "a route has at least two corners")
        data["waypoints_m"] = [_position_of(point, patch) for point in points]
    elif patch.field == "default_speed_mps":
        _number(patch, above=0.0)
        data["default_speed_mps"] = float(patch.value)
    elif patch.field == "closed_loop":
        if not isinstance(patch.value, bool):
            raise _bad(patch, "closed_loop is true or false")
        data["closed_loop"] = patch.value
    else:
        raise _bad(patch, "a route's waypoints_m, closed_loop or default_speed_mps can be set")
    return {**routes, patch.target_id: _validated(VenueRoute, data, patch)}, True


def _follow_route(scenario: ScenarioSpec, node_id: str, route: VenueRoute) -> ScenarioSpec:
    """Make a node follow a route of its venue: the route's corners, as offsets from the node."""
    data = scenario.model_dump(mode="python")
    profile_id = separate_profile(data, node_id)
    origin = data["nodes"][node_id]["position_m"]
    data["node_profiles"][profile_id]["mobility"] = {
        "type": "mob.waypoints.v1",
        "version": "1.0.0",
        "params": route_waypoints(route, origin),
    }
    return _validated(ScenarioSpec, data, None, "the node that follows the route")


def _position(patch: LiveEditPatch) -> list[float]:
    if (
        not isinstance(patch.value, Sequence)
        or isinstance(patch.value, str)
        or len(patch.value) != 3
    ):
        raise _bad(patch, "a position is three coordinates in metres")
    return [_finite(value, patch) for value in patch.value]


def _position_of(point: Any, patch: LiveEditPatch) -> list[float]:
    if not isinstance(point, Sequence) or isinstance(point, str) or len(point) != 3:
        raise _bad(patch, "every corner of a route is three coordinates in metres")
    return [_finite(value, patch) for value in point]


def _number(
    patch: LiveEditPatch, *, above: float | None = None, at_least: float | None = None
) -> float:
    value = patch.value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _bad(patch, "is a number")
    number = _finite(value, patch)
    if above is not None and not number > above or at_least is not None and not number >= at_least:
        raise _bad(patch, f"is a number above {above if above is not None else at_least}")
    return number


def _finite(value: Any, patch: LiveEditPatch) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise _bad(patch, "is a finite number")
    return float(value)


def _patched_version(venue: TwinVenue) -> str:
    """The next version of a venue whose version is ``major.minor.patch``: the patch raised."""
    parts = venue.version.split(".")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return f"{venue.version}+1"


# ---------------------------------------------------------------------------
# How a run takes an edit up
# ---------------------------------------------------------------------------


def runtime_commits(
    scenario: ScenarioSpec,
    patches: Sequence[LiveEditPatch],
    *,
    edit_time_s: float,
    edit_seq: int,
    capability: EngineCapabilityManifest,
) -> tuple[ScheduledKnobCommit, ...]:
    """The control knob commits that apply the runtime edits of ``patches`` at ``edit_time_s``.

    One commit per patch, each addressed as the knob's own declaration says — to the node, or to
    its Radio Interface — and with its value checked against the value the knob accepts. A patch
    that is no runtime edit is left out; it belongs to the plan.
    """
    knobs = {knob.knob_id: knob for knob in capability.knobs}
    commits: list[ScheduledKnobCommit] = []
    for patch in patches:
        if not is_runtime_edit(patch):
            continue
        knob_id = RUNTIME_EDIT_FIELDS[(patch.target_kind, patch.field)]
        knob = knobs.get(knob_id)
        if knob is None:
            raise SchemaValidationError(
                f"this engine has no control knob {knob_id!r}, so it cannot take the edit of"
                f" {patch.target_id!r} up while it runs",
                details={"reason": "knob_unavailable", "knob_id": knob_id},
            )
        target_id, value = _address_of(scenario, patch, knob)
        validate_against_schema(
            value,
            knob.value_json_schema,
            subject=f"the value of the edit of {patch.target_kind} {patch.target_id!r}",
            context={"target_id": patch.target_id, "field": patch.field},
        )
        commits.append(
            ScheduledKnobCommit(
                apply_at_s=edit_time_s,
                target_id=target_id,
                knob_id=knob_id,
                value=value,
                apply_boundary=knob.apply_boundary,
                dirty_graphs=knob.dirty_graphs,
                source_instance_id=f"twin-edit-{edit_seq}",
            )
        )
    return tuple(commits)


def _address_of(
    scenario: ScenarioSpec, patch: LiveEditPatch, knob: ControlKnobSpec
) -> tuple[str, Any]:
    """Where a runtime edit is applied, and the value it sets.

    The knob's declaration says at what level it is written — a node, or one of its Radio
    Interfaces — and the edit is addressed the way that level is addressed.
    """
    node_id = patch.target_id
    interface_id = ""
    if patch.target_kind == "radio_interface":
        node_id, _, interface_id = patch.target_id.partition("/")
    elif patch.target_kind == "jammer":
        jammer = scenario.jammers[patch.target_id]
        node_id, interface_id = jammer.node_id, jammer.interface_id
    if node_id not in scenario.nodes:
        raise _no_such("node", node_id)
    if knob.target_level is KnobTargetLevel.INTERFACE:
        if not interface_id:
            profile = scenario.node_profiles[scenario.nodes[node_id].profile_id]
            interface_id = profile.interfaces[0].interface_id
        return f"iface:{node_id}:{interface_id}", patch.value
    if knob.target_level is KnobTargetLevel.GLOBAL:
        return "global", patch.value
    if knob.target_level is not KnobTargetLevel.NODE:
        raise SchemaValidationError(
            f"the control knob {knob.knob_id!r} is written at the level of a"
            f" {knob.target_level.value}, which a live edit does not address",
            details={"knob_id": knob.knob_id, "reason": "knob_level_unsupported"},
        )
    return f"node:{node_id}", patch.value


class KnobScheduleHook:
    """The ``ControlStepHook`` that applies a session's timed edits to a run.

    It holds the control knob commits of the edits made to a session, in virtual time, and hands
    each to the engine at its moment. A run's plan may also schedule ``Control Policy Plugin``
    instances; ``inner`` is the hook that drives them, and this one steps aside for its decision
    instants, so that a handover policy and a live edit are both applied.

    Every commit it applies is kept as a control replay entry, so that the run's control log
    records the edit and the run can be reproduced from it.
    """

    STAGE_NAME = "twin_live_edit"

    def __init__(
        self, commits: Sequence[ScheduledKnobCommit], inner: ControlStepHook | None = None
    ) -> None:
        self._commits = sorted(
            commits, key=lambda commit: (commit.apply_at_s, commit.target_id, commit.knob_id)
        )
        self._inner = inner
        self._entries: list[ControlReplayEntry] = []
        self._their_next: float | None = None

    @property
    def commits(self) -> tuple[ScheduledKnobCommit, ...]:
        return tuple(self._commits)

    def __call__(self, inner: ControlStepHook | None) -> KnobScheduleHook:
        """The hook to drive a run with, around the plan's own ``inner`` hook."""
        self._inner = inner
        return self

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        """The next instant at which this hook or the plan's own has something to apply."""
        theirs = (
            self._inner.next_decision_time(after_s, duration_s) if self._inner is not None else None
        )
        mine = next(
            (commit.apply_at_s for commit in self._commits if commit.apply_at_s > after_s + 1e-9),
            None,
        )
        if mine is None or (theirs is not None and theirs < mine):
            self._their_next = theirs
            return theirs
        self._their_next = theirs
        return mine if mine <= duration_s else None

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        """Everything due at ``sim_time_s``: the plan's policies' commits, then the edits'."""
        commits: list[ScheduledKnobCommit] = []
        if (
            self._inner is not None
            and self._their_next is not None
            and abs(self._their_next - sim_time_s) <= 1e-9
        ):
            commits.extend(self._inner.execute_decision_point(sim_time_s, engine))
        for commit in self._commits:
            if abs(commit.apply_at_s - sim_time_s) > 1e-9:
                continue
            commits.append(commit)
            self._entries.append(
                ControlReplayEntry(
                    sim_time_s=sim_time_s,
                    stage_name=self.STAGE_NAME,
                    instance_id=commit.source_instance_id,
                    target_ids=(commit.target_id,),
                    actions=(
                        ControlAction(
                            target_id=commit.target_id,
                            knob_writes={commit.knob_id: commit.value},
                            reason="a live edit of the twin session",
                        ),
                    ),
                )
            )
        return commits

    def replay_entries(self) -> list[ControlReplayEntry]:
        theirs = self._inner.replay_entries() if self._inner is not None else []
        return [*theirs, *self._entries]

    def close(self) -> None:
        if self._inner is not None:
            self._inner.close()


# ---------------------------------------------------------------------------
# What an edit may not touch
# ---------------------------------------------------------------------------


def locked_violations(
    boundary: SiteBoundaryConfig,
    patches: Sequence[LiveEditPatch],
    scene: TwinSceneBundle | None = None,
    venue: TwinVenue | None = None,
) -> tuple[str, ...]:
    """What ``patches`` would change that belongs to the ``Live Site`` of ``boundary``.

    A locked node is changed by a patch aimed at it, at one of its Radio Interfaces or at a jammer
    on it. A locked obstacle is changed by a patch aimed at it, whatever the patch does. A switch
    aimed at a locked node by a timeline action of the scene is one too. Returns what would be
    changed, named; an empty tuple when the edit touches nothing of the site.
    """
    locked_nodes = set(boundary.locked_node_ids)
    locked_obstacles = set(boundary.locked_obstacle_ids)
    jammer_nodes: dict[str, str] = {}
    if scene is not None:
        jammer_nodes = {
            jammer_id: jammer.node_id for jammer_id, jammer in scene.scenario.jammers.items()
        }
    found: list[str] = []
    for patch in patches:
        node_id = None
        if patch.target_kind == "node":
            node_id = patch.target_id
        elif patch.target_kind == "radio_interface":
            node_id = patch.target_id.partition("/")[0]
        elif patch.target_kind == "jammer":
            node_id = jammer_nodes.get(patch.target_id)
        elif patch.target_kind == "obstacle" and patch.target_id in locked_obstacles:
            found.append(f"obstacle {patch.target_id!r}")
        if node_id in locked_nodes:
            found.append(f"node {node_id!r}")
    if scene is not None:
        for action in scene.timeline_actions:
            if action.target_id in locked_nodes:
                found.append(
                    f"node {action.target_id!r}, by a {action.kind} action of the timeline at"
                    f" {action.at_s:g} s"
                )
    del venue  # the locked obstacles are the venue's; what matters here is which ids are locked
    return tuple(dict.fromkeys(found))


def live_site_state(venue: TwinVenue, scene: TwinSceneBundle) -> dict[str, Any]:
    """The state of a venue's ``Live Site`` as a scene has it: the document whose canonical digest
    is compared with the venue's ``factory_default_snapshot_sha256``.

    It names only what the site owns, and where it stands: each locked station's position, whether
    it is in service, and the power and band of its first Radio Interface; and the names of the
    locked obstacles. Nothing a user may change is in it, so a digest of it says whether the site
    itself was left as the venue's factory default has it.
    """
    scenario = scene.scenario
    in_service = nodes_in_service(scene, 0.0)
    stations: dict[str, Any] = {}
    for node_id in venue.site_boundary.locked_node_ids:
        node = scenario.nodes.get(node_id)
        profile = scenario.node_profiles.get(node.profile_id) if node is not None else None
        first = profile.interfaces[0] if profile is not None and profile.interfaces else None
        stations[node_id] = {
            "position_m": list(node.position_m) if node is not None else None,
            "online": bool(in_service.get(node_id, True)),
            "tx_power_dbm": first.tx_power_dbm if first is not None else None,
            "band_center_hz": first.band_center_hz if first is not None else None,
            "bandwidth_hz": first.bandwidth_hz if first is not None else None,
        }
    return {
        "venue_id": venue.venue_id,
        "venue_version": venue.version,
        "boundary_statement": venue.site_boundary.boundary_statement,
        "base_stations": stations,
        "obstacles": {
            obstacle.obstacle_id: obstacle.name
            for obstacle in venue.obstacles
            if obstacle.obstacle_id in venue.site_boundary.locked_obstacle_ids
        },
    }


def live_site_full_state(venue: TwinVenue, scene: TwinSceneBundle) -> dict[str, Any]:
    """Everything about a ``Live Site`` as a scene and its venue have it.

    For each locked node: the node itself and the whole of its profile — where it stands, how it
    moves, and every Radio Interface with its antenna, its power, its band, its bandwidth and its
    protocol stack. For each locked obstacle: the whole body. This is what is compared, point by
    point, with the first scene stored for the venue; :func:`live_site_state` is the smaller
    document a venue's factory digest is taken over.
    """
    scenario = scene.scenario
    nodes: dict[str, Any] = {}
    for node_id in venue.site_boundary.locked_node_ids:
        node = scenario.nodes.get(node_id)
        if node is None:
            nodes[node_id] = None
            continue
        nodes[node_id] = {
            "node": node.model_dump(mode="json"),
            "profile": (
                scenario.node_profiles[node.profile_id].model_dump(mode="json")
                if node.profile_id in scenario.node_profiles
                else None
            ),
        }
    locked = set(venue.site_boundary.locked_obstacle_ids)
    return {
        "nodes": nodes,
        "obstacles": {
            obstacle.obstacle_id: obstacle.model_dump(mode="json")
            for obstacle in venue.obstacles
            if obstacle.obstacle_id in locked
        },
    }


def _changed_paths(baseline: Any, current: Any, where: str = "") -> list[str]:
    """The paths at which ``current`` differs from ``baseline``, as far as the first difference."""
    if isinstance(baseline, dict) and isinstance(current, dict):
        found: list[str] = []
        for key in sorted({*baseline, *current}):
            if key not in baseline or key not in current:
                found.append(f"{where}.{key}" if where else key)
            else:
                found.extend(
                    _changed_paths(baseline[key], current[key], f"{where}.{key}" if where else key)
                )
        return found
    if isinstance(baseline, list) and isinstance(current, list) and len(baseline) == len(current):
        found = []
        for index, (was, is_now) in enumerate(zip(baseline, current, strict=True)):
            found.extend(_changed_paths(was, is_now, f"{where}[{index}]"))
        return found
    return [] if baseline == current else [where or "value"]


def locked_state_changes(
    venue: TwinVenue,
    scene: TwinSceneBundle,
    *,
    baseline_scene: TwinSceneBundle | None,
    baseline_venue: TwinVenue | None,
) -> tuple[str, ...]:
    """Where the locked things of a ``Live Site`` differ from their baseline.

    The baseline is the first scene stored for a venue, for its locked nodes, and the venue's
    first version with a site, for its locked obstacles. What has no baseline — a venue whose
    site has never been in a stored scene — has nothing to be measured against and is not
    reported here; the scene that first binds it becomes the baseline.
    """
    found: list[str] = []
    boundary = venue.site_boundary
    if baseline_scene is not None and boundary.locked_node_ids:
        was = live_site_full_state(venue, baseline_scene)["nodes"]
        is_now = live_site_full_state(venue, scene)["nodes"]
        for node_id in boundary.locked_node_ids:
            if was.get(node_id) is None or is_now.get(node_id) is None:
                continue
            changed = _changed_paths(was[node_id], is_now[node_id])
            if changed:
                found.append(
                    f"node {node_id!r} is not as the site's baseline has it: {', '.join(changed)}"
                )
    if baseline_venue is not None and boundary.locked_obstacle_ids:
        was = {obstacle.obstacle_id: obstacle for obstacle in baseline_venue.obstacles}
        is_now = {obstacle.obstacle_id: obstacle for obstacle in venue.obstacles}
        for obstacle_id in boundary.locked_obstacle_ids:
            if obstacle_id not in was or obstacle_id not in is_now:
                continue
            changed = _changed_paths(
                was[obstacle_id].model_dump(mode="json"),
                is_now[obstacle_id].model_dump(mode="json"),
            )
            if changed:
                found.append(
                    f"obstacle {obstacle_id!r} is not as the venue's baseline has it:"
                    f" {', '.join(changed)}"
                )
    return tuple(found)


def refuse_locked_scene(
    venue: TwinVenue,
    scene: TwinSceneBundle,
    *,
    baseline_scene: TwinSceneBundle | None = None,
    baseline_venue: TwinVenue | None = None,
) -> tuple[str, ...]:
    """What a scene as a whole does to the ``Live Site`` of ``venue``, if anything.

    A fault or a timed action that takes a locked station out of service, or aims anything at it, is
    one. When the venue names the factory default of its site by digest, the site's state as the
    scene has it must hash to that digest; the state is written up as the venue's first version
    with a site (``baseline_venue``) names it, since that is the document the digest was taken
    over, whatever later version the scene is bound to. And the locked nodes' and obstacles'
    every field must be as they are in the baseline — the first scene stored for the venue and
    the venue's first version with a site — whenever there is one.

    A venue that locks nodes and names no factory default for them has nothing a scene can be
    verified against, and no scene is taken for it at all: not the first, which would otherwise
    stand as its own baseline. Its locked obstacles are still held to the venue's first version
    with a site, since those live in the venue and not in a scene.
    """
    boundary = venue.site_boundary
    if not boundary.has_live_site:
        return ()
    found: list[str] = []
    for fault_id, fault in sorted(scene.scenario.faults.items()):
        if fault.rule.type != "fault.node_outage.v1":
            continue
        hit = sorted(
            set(expand_control_scope(fault.target_scope, scene.scenario))
            & set(boundary.locked_node_ids)
        )
        if hit:
            found.append(f"fault {fault_id!r} takes {', '.join(hit)} out of service")
    for action in scene.timeline_actions:
        if action.target_id in boundary.locked_node_ids:
            found.append(f"a {action.kind} action of the timeline is aimed at {action.target_id!r}")
    factory = boundary.factory_default_snapshot_sha256
    if boundary.locked_node_ids and factory is None:
        # Nothing to verify the locked nodes against. The venue's own word that it locks them is
        # all there is, and a scene brought by a client would be measured against nothing — or
        # against an earlier scene a client brought, which says no more about the factory. So no
        # scene is taken for such a venue: one that locks nodes names the factory default of its
        # site, and a venue that names none is put right before its scenes are.
        found.append(
            "the venue locks nodes of its Live Site but names no factory default to verify them"
            " against: " + ", ".join(boundary.locked_node_ids)
        )
    named_as = baseline_venue if baseline_venue is not None else venue
    if factory is not None and _digest_of(live_site_state(named_as, scene)) != factory:
        found.append(
            "the Live Site is not as its factory default has it: "
            + ", ".join(boundary.locked_node_ids)
        )
    if boundary.locked_node_ids or boundary.locked_obstacle_ids:
        found.extend(
            locked_state_changes(
                venue, scene, baseline_scene=baseline_scene, baseline_venue=baseline_venue
            )
        )
    return tuple(found)


def _digest_of(document: Mapping[str, Any]) -> str:
    return sha256_canonical(document)
