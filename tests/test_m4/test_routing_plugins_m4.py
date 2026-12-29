"""Two ``Control Policy Plugin`` s that write ``routing.next_hop`` (M4-T06): the dynamic routing
of a tactical MANET (``plugins_examples.manet_routing``) and the handover between satellites that
reads the ``Inter-Satellite Link`` s (``plugins_examples.isl_routing_policy``).

Each policy is driven by hand through the ``ControlPolicyPlugin`` contract with views shaped as
the engine writes them. Its state is rebuilt from JSON after every batch, as the control bridge
hands it back, and what it returns is given to the bridge's own validation and to the engine's
schema of the knob: a value either would refuse fails here.

``tests/test_m4`` is not a package, so this file imports nothing from another test directory.
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import random
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

import pytest

from plugins_examples import isl_routing_policy, manet_routing
from plugins_examples.isl_routing_policy import (
    IslRoutingPolicy,
    isl_routing_policy_manifest,
)
from plugins_examples.manet_routing import ManetRoutingPolicy, manet_routing_manifest
from wsim.compiler import validate_against_schema
from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    ExecutionIsolation,
    PluginKind,
    SchemaValidationError,
    SimViewSnapshot,
)
from wsim.contracts.ipc import TickBatchRequest
from wsim.contracts.protocols import ReadOnlyBlackboard
from wsim.engine_ref import reference_capability_manifest
from wsim.runtime import CENTRALIZED_STATE_KEY
from wsim.runtime.control_bridge import jsonable, make_tick_response

NEXT_HOP = "routing.next_hop"
#: The floor on a link of the MANET policy when a scenario does not move it.
FLOOR_DBM = -105.0
#: The destination of every route of the MANET scenes: the one gateway in the scope.
GW = "gw"

# ---------------------------------------------------------------------------
# A hand-driven run of a policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _EmptyBlackboard:
    def get(self, target_id: str, topic: str, default: Any = None) -> Any:
        return default

    def snapshot(self) -> dict[str, Any]:
        return {}


@dataclass(frozen=True)
class _NoDraws:
    """A source of random numbers that fails the test when drawn from."""

    stream_id = "routing-plugins-test"

    def random(self) -> float:
        raise AssertionError("the policies have no use for a random number")

    def uniform(self, low: float, high: float) -> float:
        raise AssertionError("the policies have no use for a random number")

    def gauss(self, mu: float, sigma: float) -> float:
        raise AssertionError("the policies have no use for a random number")

    def integers(self, low: int, high: int) -> int:
        raise AssertionError("the policies have no use for a random number")

    def fork(self, sub_key: str) -> DeterministicRng:
        raise AssertionError("the policies have no use for a random number")


_EMPTY_BLACKBOARD: ReadOnlyBlackboard = _EmptyBlackboard()
_NEUTRAL_RNG: DeterministicRng = _NoDraws()


@dataclass
class Drive:
    """A hand-driven run of a policy: every batch it was given and every action it returned, as
    ``(when, which node, which next hop)``.

    The policy is given no blackboard and a source of random numbers that fails the test if
    drawn from: the policy has no use for either. Its state is rebuilt from JSON after every
    batch, as the control bridge hands a policy its state back.
    """

    policy: Any
    params: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    actions: list[tuple[float, str, Any]] = field(default_factory=list)

    def at(self, at_s: float, *views: SimViewSnapshot) -> list[ControlAction]:
        actions, states, _ = self.policy.on_tick_batch(
            at_s,
            {view.target_id: view for view in views},
            {CENTRALIZED_STATE_KEY: self.state},
            _EMPTY_BLACKBOARD,
            {CENTRALIZED_STATE_KEY: _NEUTRAL_RNG},
            self.params,
        )
        self.state = jsonable(states[CENTRALIZED_STATE_KEY], what="state")
        found = [actions[target_id] for target_id in sorted(actions)]
        self.actions.extend(
            (
                at_s,
                action.target_id[len("node:") :],
                action.knob_writes[NEXT_HOP]["next_hop_node_id"],
            )
            for action in found
        )
        return found


def node_view(
    node_id: str,
    at_s: float,
    *,
    heard: Mapping[str, Any] | None = None,
    linked: Iterable[str] = (),
    roles: tuple[str, ...] = ("terminal",),
    online: bool | None = None,
    enabled: bool | None = None,
    link_up: Mapping[str, bool] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> SimViewSnapshot:
    """A node's view as the engine writes it at ``at_s``: its roles, what it hears of the nodes
    around it (``neighbor_rsrp_dbm``, in dBm) and the nodes its ``Logical Link`` s join it to.

    ``online``, ``enabled`` and ``link_up`` are the optional keys the policy reads: whether the
    node is online (``node_online``, and the engine's own ``node_enabled``) and whether the link
    to each neighbour stands. What is left out, the view does not say; ``extra`` replaces what
    the view carries under a key of its own.
    """
    carried: dict[str, Any] = {"roles": list(roles), "neighbor_rsrp_dbm": dict(heard or {})}
    if online is not None:
        carried["node_online"] = online
    if enabled is not None:
        carried["node_enabled"] = enabled
    if link_up is not None:
        carried["neighbor_link_up"] = dict(link_up)
    carried.update(extra or {})
    return SimViewSnapshot(
        sim_time_s=at_s,
        target_id=f"node:{node_id}",
        active_neighbors=tuple(linked),
        extra=carried,
    )


def gateway(
    at_s: float, heard: Mapping[str, Any] | None = None, **keywords: Any
) -> SimViewSnapshot:
    """The view of ``GW``, a gateway: the destination of every route when a scene names none."""
    return node_view(GW, at_s, heard=heard, roles=("gateway",), **keywords)


def manet(**params: Any) -> Drive:
    """The MANET routing policy, given ``params``, with no route decided yet."""
    return Drive(ManetRoutingPolicy(), params)


def changes_of(drive: Drive, node: str) -> list[tuple[float, Any]]:
    """``(when, which next hop)`` of every action the run returned for ``node``."""
    return [(at_s, hop) for at_s, named, hop in drive.actions if named == node]


def way_to_the_gateway(at_s: float, *, direct: bool) -> list[SimViewSnapshot]:
    """``n1`` reaches the gateway over ``r1``. With ``direct`` it also hears the gateway itself,
    at -90 dBm: one hop, where the way over the relay is two."""
    heard = {"r1": -80.0, GW: -90.0} if direct else {"r1": -80.0}
    return [
        node_view("n1", at_s, heard=heard),
        node_view("r1", at_s, heard={GW: -80.0}),
        gateway(at_s),
    ]


# ---------------------------------------------------------------------------
# The MANET policy: its declaration
# ---------------------------------------------------------------------------


def test_the_manet_policy_is_declared_as_a_centralized_writer_of_routing_next_hop() -> None:
    manifest = manet_routing_manifest()

    assert manifest.plugin_id == "plugins_examples.manet_routing"
    assert manifest.version == "1.0.0"
    assert manifest.kind is PluginKind.CONTROL_POLICY
    assert manifest.execution_mode is ControlExecutionMode.CENTRALIZED
    assert manifest.isolation is ExecutionIsolation.IN_PROCESS
    assert manifest.stage is not None and manifest.stage.stage_name == "mobility_handover"
    assert manifest.writes_knobs == (NEXT_HOP,)
    assert manifest.requires_knobs == (NEXT_HOP,)
    assert manifest.entrypoint == "plugins_examples.manet_routing:ManetRoutingPolicy"
    assert manifest.requires_observables == (manet_routing.NEIGHBORS_OBSERVABLE,)
    # The engine publishes what the policy reads and lets it write what it declares.
    engine = reference_capability_manifest()
    assert set(manifest.requires_observables) <= set(engine.observables)
    assert {knob.knob_id for knob in engine.knobs} >= set(manifest.writes_knobs)
    # Nothing fires it per packet: it is asked for a whole batch at a control instant and holds
    # no topic of the Control Blackboard.
    assert sorted(
        name
        for name in vars(ManetRoutingPolicy)
        if not name.startswith("_") and callable(getattr(ManetRoutingPolicy, name))
    ) == ["fallback_batch", "on_tick_batch"]
    assert not manifest.reads_blackboard_topics and not manifest.writes_blackboard_topics
    # The compiler checks a binding's parameters against its schema before a run.
    sound = {"min_link_rsrp_dbm": -100.0, "objective": "max_min_rsrp", "symmetric_links": True}
    validate_against_schema(sound, manifest.config_schema, subject="params")
    unreadable: list[dict[str, Any]] = [
        {"min_link_rsrp_dbm": "loud"},
        {"objective": "fastest"},
        {"hysteresis_s": -1.0},
        {"min_route_hold_s": None},
        {"symmetric_links": "yes"},
        {"unknown": 1},
    ]
    for unsound in unreadable:
        with pytest.raises(SchemaValidationError):
            validate_against_schema(unsound, manifest.config_schema, subject="params")


# ---------------------------------------------------------------------------
# The MANET policy: which route is taken
# ---------------------------------------------------------------------------


def test_a_node_is_routed_to_the_destination_over_what_it_hears() -> None:
    """A lone gateway in the scope is where every route leads when none is named."""
    drive = manet()

    found = drive.at(0.0, node_view("n1", 0.0, heard={GW: -80.0}, linked=(GW,)), gateway(0.0))

    assert drive.actions == [(0.0, "n1", GW)]
    assert len(found) == 1 and found[0].target_id == "node:n1"
    write = found[0].knob_writes[NEXT_HOP]
    assert write["dst_node_id"] == GW
    assert write["next_hop_node_id"] == GW
    assert write["reason"] == found[0].reason and GW in write["reason"]


def test_a_named_destination_is_routed_to_over_a_louder_gateway() -> None:
    drive = manet(destination_node_id=GW)

    found = drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -95.0, "gw2": -60.0}),
        gateway(0.0),
        node_view("gw2", 0.0, roles=("gateway",)),
    )

    assert drive.actions == [(0.0, "n1", GW)]
    assert found[0].knob_writes[NEXT_HOP]["dst_node_id"] == GW


def test_a_destination_no_node_hears_is_reached_by_no_route() -> None:
    drive = manet(destination_node_id="core")

    views = [node_view("n1", 0.0, heard={GW: -80.0}), gateway(0.0)]
    assert drive.at(0.0, *views) == []
    assert drive.at(1.0, *views) == []


def test_without_a_destination_no_gateway_or_several_refuse_the_parameters() -> None:
    scenes = (
        (node_view("n1", 0.0, heard={"n2": -80.0}), node_view("n2", 0.0, heard={GW: -80.0})),
        (gateway(0.0), node_view("gw2", 0.0, roles=("gateway",))),
    )
    for views in scenes:
        with pytest.raises(SchemaValidationError) as refused:
            manet().at(0.0, *views)

        assert refused.value.http_status == 400
        assert refused.value.details == {
            "reason": "invalid_parameter",
            "parameter": "destination_node_id",
        }


def test_a_node_out_of_range_of_the_destination_is_routed_through_a_relay() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"r1": -80.0}),
        node_view("r1", 0.0, heard={GW: -80.0, "n1": -80.0}),
        gateway(0.0),
    )

    # The relay is routed like any other node: its own next hop is the gateway.
    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_the_route_with_the_fewest_hops_is_taken_whatever_the_levels() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -104.0, "r1": -60.0}),
        node_view("r1", 0.0, heard={GW: -60.0}),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "n1", GW), (0.0, "r1", GW)]


def test_among_routes_of_as_many_hops_the_strongest_weakest_link_wins() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"a": -70.0, "b": -65.0}),
        node_view("a", 0.0, heard={GW: -70.0}),
        node_view("b", 0.0, heard={GW: -100.0}),
        gateway(0.0),
    )

    # The way over b starts with the louder link and ends with the weaker one. A batch's
    # actions come in node order.
    assert drive.actions == [(0.0, "a", GW), (0.0, "b", GW), (0.0, "n1", "a")]


def test_between_equal_routes_the_one_whose_path_reads_smallest_is_taken() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"aa": -80.0, "a": -80.0}),
        node_view("a", 0.0, heard={GW: -80.0}),
        node_view("aa", 0.0, heard={GW: -80.0}),
        node_view("z", 0.0, heard={"a2": -80.0}),
        node_view("a2", 0.0, heard={"y": -80.0, "x": -80.0}),
        node_view("x", 0.0, heard={GW: -80.0}),
        node_view("y", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    # (n1, a, gw) reads before (n1, aa, gw), and (z, a2, x, gw) before (z, a2, y, gw).
    assert drive.actions == [
        (0.0, "a", GW),
        (0.0, "a2", "x"),
        (0.0, "aa", GW),
        (0.0, "n1", "a"),
        (0.0, "x", GW),
        (0.0, "y", GW),
        (0.0, "z", "a2"),
    ]


def test_by_the_strongest_weakest_link_a_longer_route_can_be_taken() -> None:
    views = [
        node_view("n1", 0.0, heard={GW: -95.0, "r1": -70.0}),
        node_view("r1", 0.0, heard={GW: -70.0}),
        gateway(0.0),
    ]

    # By the fewest hops the one link to the gateway is the route ...
    fewest = manet()
    fewest.at(0.0, *views)
    assert fewest.actions == [(0.0, "n1", GW), (0.0, "r1", GW)]
    # ... and by the strongest weakest link the two strong links are.
    strongest = manet(objective="max_min_rsrp")
    strongest.at(0.0, *views)
    assert strongest.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_by_the_strongest_weakest_link_ties_go_to_the_fewest_hops_then_the_path() -> None:
    drive = manet(objective="max_min_rsrp")

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"aa": -80.0, "b": -80.0, "a": -80.0}),
        node_view("a", 0.0, heard={GW: -80.0}),
        node_view("aa", 0.0, heard={GW: -80.0}),
        node_view("b", 0.0, heard={"c": -80.0}),
        node_view("c", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    assert drive.actions == [
        (0.0, "a", GW),
        (0.0, "aa", GW),
        (0.0, "b", "c"),
        (0.0, "c", GW),
        (0.0, "n1", "a"),
    ]


def test_by_the_strongest_weakest_link_a_route_may_begin_where_the_next_hop_would_not_go() -> None:
    """``b`` reaches the gateway best over ``c``. ``a`` reaches it only over ``b``, on a link as
    weak as the one from ``b`` straight down to the gateway: that link is the weakest of either
    route of ``a``, so the shorter one is taken — the one that begins with a route ``b`` itself
    would not take."""

    drive = manet(objective="max_min_rsrp")

    drive.at(
        0.0,
        node_view("a", 0.0, heard={"b": -104.0}),
        node_view("b", 0.0, heard={GW: -104.0, "c": -85.0}),
        node_view("c", 0.0, heard={GW: -60.0}),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "a", "b"), (0.0, "b", "c"), (0.0, "c", GW)]


def test_a_link_below_the_floor_is_never_taken_even_as_the_shortest_way() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -110.0, "r1": -80.0}),
        node_view("r1", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_a_relay_whose_own_way_on_is_below_the_floor_is_not_routed_through() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"r1": -60.0, "r2": -90.0}),
        node_view("r1", 0.0, heard={GW: -110.0, "r2": -70.0}),
        node_view("r2", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    # r1 is the loudest node n1 hears, but it reaches the gateway only over r2.
    assert drive.actions == [(0.0, "n1", "r2"), (0.0, "r1", "r2"), (0.0, "r2", GW)]


def test_a_link_at_the_floor_is_taken_and_the_floor_is_a_parameter() -> None:
    at_the_floor = [node_view("n1", 0.0, heard={GW: FLOOR_DBM}), gateway(0.0)]
    below = [node_view("n1", 0.0, heard={GW: -108.0}), gateway(0.0)]

    default = manet()
    default.at(0.0, *at_the_floor)
    assert default.actions == [(0.0, "n1", GW)]
    kept_out = manet()
    assert kept_out.at(0.0, *below) == []
    lowered = manet(min_link_rsrp_dbm=-110.0)
    lowered.at(0.0, *below)
    assert lowered.actions == [(0.0, "n1", GW)]


# ---------------------------------------------------------------------------
# The MANET policy over time: a route that fails, a route that could be better
# ---------------------------------------------------------------------------


def test_nothing_is_written_while_the_topology_stands_still() -> None:
    drive = manet()

    def scene(at_s: float) -> list[SimViewSnapshot]:
        fading = 0.1 * (round(at_s * 4) % 3)  # the levels move; which route is best does not
        return [
            node_view("n1", at_s, heard={"r1": -80.0 + fading, "r2": -90.0 + fading}),
            node_view("r1", at_s, heard={GW: -80.0, "n1": -85.0}),
            node_view("r2", at_s, heard={GW: -75.0, "n1": -85.0}),
            gateway(at_s),
        ]

    drive.at(0.0, *scene(0.0))
    for step in range(1, 40):
        assert drive.at(0.25 * step, *scene(0.25 * step)) == []

    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW), (0.0, "r2", GW)]


def test_a_link_that_fell_below_the_floor_moves_the_route_to_a_relay_at_once() -> None:
    """The link to the gateway sinks below the floor at 1 s: the node is sent over the relay at
    its next decision, though it owes a hundred seconds of both guards."""

    def relay(at_s: float) -> SimViewSnapshot:
        return node_view("r1", at_s, heard={GW: -80.0})

    drive = manet(hysteresis_s=100.0, min_route_hold_s=100.0)
    drive.at(0.0, node_view("n1", 0.0, heard={GW: -70.0, "r1": -80.0}), relay(0.0), gateway(0.0))
    assert changes_of(drive, "n1") == [(0.0, GW)]

    found = drive.at(
        1.0,
        node_view("n1", 1.0, heard={GW: -110.0, "r1": -80.0}),
        relay(1.0),
        gateway(1.0),
    )

    assert changes_of(drive, "n1") == [(0.0, GW), (1.0, "r1")]
    assert "-105 dBm" in found[0].reason


def test_a_next_hop_whose_link_went_down_is_left_at_once() -> None:
    drive = manet(hysteresis_s=100.0, min_route_hold_s=100.0)
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))

    found = drive.at(
        1.0,
        node_view("n1", 1.0, heard={"r1": -80.0, GW: -90.0}, link_up={"r1": False}),
        node_view("r1", 1.0, heard={GW: -80.0}),
        gateway(1.0),
    )

    assert changes_of(drive, "n1") == [(0.0, "r1"), (1.0, GW)]
    assert "down" in found[0].reason


def test_a_next_hop_that_went_offline_is_left_at_once() -> None:
    drive = manet(hysteresis_s=100.0, min_route_hold_s=100.0)
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))

    found = drive.at(
        1.0,
        node_view("n1", 1.0, heard={"r1": -80.0, GW: -90.0}),
        node_view("r1", 1.0, heard={GW: -80.0}, online=False),
        gateway(1.0),
    )

    assert changes_of(drive, "n1") == [(0.0, "r1"), (1.0, GW)]
    assert "offline" in found[0].reason
    # The relay is offline and hears nothing: its own route is cleared.
    assert changes_of(drive, "r1") == [(0.0, GW), (1.0, None)]


def test_a_better_route_waits_for_the_hysteresis_and_the_least_time_a_route_is_kept() -> None:
    """At 2 s the node hears the gateway itself: a shorter way than the one over the relay. The
    node keeps its route until the better one has lasted ``hysteresis_s`` without a break and it
    has kept its own for ``min_route_hold_s``; whichever ends later decides."""

    def run(**params: Any) -> list[tuple[float, Any]]:
        drive = manet(**params)
        drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
        for step in range(4, 13):
            at_s = 0.5 * step
            drive.at(at_s, *way_to_the_gateway(at_s, direct=True))
        return changes_of(drive, "n1")

    assert run(hysteresis_s=3.0, min_route_hold_s=1.0) == [(0.0, "r1"), (5.0, GW)]
    assert run(hysteresis_s=0.5, min_route_hold_s=5.0) == [(0.0, "r1"), (5.0, GW)]
    assert run(hysteresis_s=1.0, min_route_hold_s=3.0) == [(0.0, "r1"), (3.0, GW)]
    assert run(hysteresis_s=0.0, min_route_hold_s=0.0) == [(0.0, "r1"), (2.0, GW)]


def test_a_better_route_that_does_not_last_starts_its_time_over() -> None:
    drive = manet(hysteresis_s=1.0, min_route_hold_s=0.0)
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
    for step, direct in enumerate((True, False, True, True, True), start=4):
        drive.at(0.5 * step, *way_to_the_gateway(0.5 * step, direct=direct))

    # Better at 2 s, gone at 2.5 s, better again from 3 s: a whole second from then is 4 s.
    assert changes_of(drive, "n1") == [(0.0, "r1"), (4.0, GW)]


def test_a_route_is_kept_through_an_alternative_that_never_stays_better() -> None:
    drive = manet(hysteresis_s=1.0, min_route_hold_s=0.0)
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
    for step in range(4, 24):
        at_s = 0.5 * step
        drive.at(at_s, *way_to_the_gateway(at_s, direct=step % 2 == 0))

    assert changes_of(drive, "n1") == [(0.0, "r1")]


def test_a_route_whose_next_hop_no_longer_leads_to_the_destination_is_dropped() -> None:
    """``n2`` reaches the gateway over ``n1``. Then ``n1`` loses the gateway and ``n2`` gains
    it: left alone, ``n2`` would send to ``n1`` and ``n1`` back to ``n2``. A next hop that no
    longer comes nearer the destination than the node itself is dropped at once."""
    drive = manet(hysteresis_s=100.0, min_route_hold_s=100.0)
    drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -70.0, "n2": -70.0}),
        node_view("n2", 0.0, heard={"n1": -70.0}),
        gateway(0.0),
    )
    assert drive.actions == [(0.0, "n1", GW), (0.0, "n2", "n1")]

    drive.at(
        1.0,
        node_view("n1", 1.0, heard={"n2": -70.0}),
        node_view("n2", 1.0, heard={"n1": -70.0, GW: -70.0}),
        gateway(1.0),
    )

    assert drive.actions[2:] == [(1.0, "n1", "n2"), (1.0, "n2", GW)]


def test_a_node_that_can_no_longer_reach_the_destination_has_its_route_cleared() -> None:
    drive = manet()
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))

    def lost(at_s: float) -> list[SimViewSnapshot]:
        return [node_view("n1", at_s, heard={"r1": -80.0}), node_view("r1", at_s), gateway(at_s)]

    found = drive.at(1.0, *lost(1.0))

    assert drive.actions == [
        (0.0, "n1", "r1"),
        (0.0, "r1", GW),
        (1.0, "n1", None),
        (1.0, "r1", None),
    ]
    cleared = found[0].knob_writes[NEXT_HOP]
    assert cleared["dst_node_id"] == GW
    assert cleared["next_hop_node_id"] is None
    assert cleared["reason"] == found[0].reason and GW in cleared["reason"]
    assert drive.at(2.0, *lost(2.0)) == []


def test_the_route_returns_at_once_when_the_node_reaches_the_destination_again() -> None:
    drive = manet(hysteresis_s=100.0, min_route_hold_s=100.0)
    drive.at(0.0, node_view("n1", 0.0, heard={GW: -80.0}), gateway(0.0))
    drive.at(1.0, node_view("n1", 1.0), gateway(1.0))
    drive.at(2.0, node_view("n1", 2.0, heard={GW: -85.0}), gateway(2.0))

    assert changes_of(drive, "n1") == [(0.0, GW), (1.0, None), (2.0, GW)]


def test_a_node_that_has_never_reached_the_destination_is_given_no_route() -> None:
    drive = manet()
    views = [node_view("n1", 0.0, heard={"r1": -80.0}), node_view("r1", 0.0), gateway(0.0)]

    assert drive.at(0.0, *views) == []
    assert drive.at(1.0, *views) == []


def test_a_node_is_never_routed_to_itself_and_the_destination_is_never_routed() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"n1": -10.0, GW: -80.0}),
        gateway(0.0, heard={"n1": -60.0}),
    )

    assert drive.actions == [(0.0, "n1", GW)]
    alone = manet()
    assert alone.at(0.0, node_view("n1", 0.0, heard={"n1": -10.0}), gateway(0.0)) == []


# ---------------------------------------------------------------------------
# The MANET policy: what it reads
# ---------------------------------------------------------------------------


def test_the_routes_do_not_depend_on_the_order_the_views_and_the_samples_come_in() -> None:
    def scene(at_s: float, *, backwards: bool) -> list[SimViewSnapshot]:
        heard = {
            "n1": {"b": -80.0, "aa": -80.0, "a": -80.0},
            "a": {"y": -80.0, "x": -80.0},
            "aa": {GW: -80.0},
            "x": {GW: -80.0},
            "y": {GW: -80.0},
            "b": {GW: -80.0},
        }
        if backwards:
            heard = {
                node: dict(reversed(list(table.items())))
                for node, table in reversed(list(heard.items()))
            }
        views = [node_view(node, at_s, heard=table) for node, table in heard.items()]
        views.append(gateway(at_s, heard={"n1": -60.0}))
        return views[::-1] if backwards else views

    def written(actions: list[ControlAction]) -> list[tuple[str, dict[str, Any]]]:
        return [(action.target_id, action.knob_writes) for action in actions]

    for objective in ("min_hops", "max_min_rsrp"):
        first = manet(objective=objective)
        second = manet(objective=objective)
        other_way_round = manet(objective=objective)
        ahead = first.at(0.0, *scene(0.0, backwards=False))

        # A second run decides as the first did, and so does one given the same scene with
        # every table and every view last where the first had it first.
        assert ahead == second.at(0.0, *scene(0.0, backwards=False))
        reversed_scene = other_way_round.at(0.0, *scene(0.0, backwards=True))
        # Six nodes are routed, two of them between equals.
        assert len(written(ahead)) == 6
        assert written(reversed_scene) == written(ahead)
        assert json.dumps(other_way_round.state, sort_keys=True) == json.dumps(
            first.state, sort_keys=True
        )


@pytest.mark.parametrize(
    "sample",
    [math.nan, math.inf, -math.inf, True, False, "-80.0", None, [-80.0], {"dbm": -80.0}],
)
def test_a_sample_that_is_not_a_finite_level_is_skipped(sample: Any) -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={"r1": -80.0, GW: sample}),
        node_view("r1", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    # Read as a level, the sample would be the one hop to the gateway.
    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_a_sample_whose_key_is_not_a_node_id_is_skipped() -> None:
    table: dict[Any, Any] = {"r1": -80.0, "": -60.0, 7: -60.0, None: -60.0, ("gw",): -60.0}
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, extra={"neighbor_rsrp_dbm": table}),
        node_view("r1", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_a_table_that_is_not_a_mapping_says_the_node_hears_nothing() -> None:
    drive = manet()
    drive.at(0.0, node_view("n1", 0.0, heard={GW: -80.0}), gateway(0.0))

    for step, table in enumerate((None, [-80.0], "-80", {"gw": [-80.0]}), start=1):
        at_s = 1.0 * step
        drive.at(at_s, node_view("n1", at_s, extra={"neighbor_rsrp_dbm": table}), gateway(at_s))
        # The first takes the route away; the others find no route left to take.
        assert drive.actions == [(0.0, "n1", GW), (1.0, "n1", None)]


def test_a_heard_node_no_logical_link_joins_the_node_to_is_not_its_next_hop() -> None:
    """The engine sends a packet back as unregistered when it is addressed to a node no
    ``Logical Link`` joins the sender to: where the view names a node's links, only a node
    among them is taken as its next hop."""
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -60.0, "r1": -70.0}, linked=("r1",)),
        node_view("r1", 0.0, heard={GW: -80.0}, linked=(GW,)),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]


def test_where_a_view_names_no_links_what_the_node_hears_decides() -> None:
    drive = manet()

    drive.at(
        0.0,
        node_view("n1", 0.0, heard={GW: -60.0, "r1": -70.0}),
        node_view("r1", 0.0, heard={GW: -80.0}),
        gateway(0.0),
    )

    assert drive.actions == [(0.0, "n1", GW), (0.0, "r1", GW)]


def test_an_offline_node_is_neither_routed_through_nor_given_a_route() -> None:
    offline: list[dict[str, Any]] = [{"online": False}, {"enabled": False}]
    for gone in offline:
        drive = manet()

        found = drive.at(
            0.0,
            node_view("n1", 0.0, heard={"r1": -60.0, "r2": -95.0}),
            node_view("r1", 0.0, heard={GW: -60.0}, **gone),
            node_view("r2", 0.0, heard={GW: -60.0}),
            gateway(0.0),
        )

        # r1 is the louder way on; r2 is the one that stands.
        assert drive.actions == [(0.0, "n1", "r2"), (0.0, "r2", GW)]
        assert [action.target_id for action in found] == ["node:n1", "node:r2"]


def test_nobody_is_routed_to_a_destination_that_is_offline() -> None:
    drive = manet()

    drive.at(0.0, node_view("n1", 0.0, heard={GW: -80.0}), gateway(0.0, online=False))

    assert drive.actions == []


def test_with_symmetric_links_a_link_heard_on_one_side_alone_is_not_taken() -> None:
    def one_side(at_s: float) -> list[SimViewSnapshot]:
        return [
            node_view("n1", at_s, heard={"r1": -80.0}),
            node_view("r1", at_s, heard={GW: -80.0}),
            gateway(at_s),
        ]

    def both_sides(at_s: float) -> list[SimViewSnapshot]:
        return [
            node_view("n1", at_s, heard={"r1": -80.0}),
            node_view("r1", at_s, heard={"n1": -80.0, GW: -80.0}),
            gateway(at_s, heard={"r1": -80.0}),
        ]

    heard_alone = manet()
    heard_alone.at(0.0, *one_side(0.0))
    assert heard_alone.actions == [(0.0, "n1", "r1"), (0.0, "r1", GW)]
    symmetric = manet(symmetric_links=True)
    assert symmetric.at(0.0, *one_side(0.0)) == []
    symmetric.at(0.5, *both_sides(0.5))
    assert symmetric.actions == [(0.5, "n1", "r1"), (0.5, "r1", GW)]


# ---------------------------------------------------------------------------
# The MANET policy: what it refuses, and where it keeps what it remembers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"min_link_rsrp_dbm": math.nan}, "min_link_rsrp_dbm"),
        ({"min_link_rsrp_dbm": math.inf}, "min_link_rsrp_dbm"),
        ({"min_link_rsrp_dbm": -math.inf}, "min_link_rsrp_dbm"),
        ({"min_link_rsrp_dbm": True}, "min_link_rsrp_dbm"),
        ({"min_link_rsrp_dbm": "-105.0"}, "min_link_rsrp_dbm"),
        ({"min_link_rsrp_dbm": None}, "min_link_rsrp_dbm"),
        ({"hysteresis_s": -0.5}, "hysteresis_s"),
        ({"hysteresis_s": math.nan}, "hysteresis_s"),
        ({"hysteresis_s": math.inf}, "hysteresis_s"),
        ({"hysteresis_s": True}, "hysteresis_s"),
        ({"min_route_hold_s": -1.0}, "min_route_hold_s"),
        ({"min_route_hold_s": math.inf}, "min_route_hold_s"),
        ({"min_route_hold_s": "1"}, "min_route_hold_s"),
        ({"min_route_hold_s": False}, "min_route_hold_s"),
        ({"objective": "fastest"}, "objective"),
        ({"objective": None}, "objective"),
        ({"objective": ["min_hops"]}, "objective"),
        ({"symmetric_links": "yes"}, "symmetric_links"),
        ({"symmetric_links": 1}, "symmetric_links"),
        ({"destination_node_id": ""}, "destination_node_id"),
        ({"destination_node_id": 7}, "destination_node_id"),
        ({"destination_node_id": ["gw"]}, "destination_node_id"),
    ],
)
def test_a_parameter_the_manet_policy_cannot_read_is_refused_as_a_schema_error(
    params: dict[str, Any], parameter: str
) -> None:
    drive = manet(**params)

    with pytest.raises(SchemaValidationError) as refused:
        drive.at(0.0, node_view("n1", 0.0, heard={GW: -80.0}), gateway(0.0))

    assert refused.value.http_status == 400
    assert refused.value.details == {"reason": "invalid_parameter", "parameter": parameter}
    assert drive.actions == [] and drive.state == {}


def test_both_guards_may_be_switched_off_and_a_negative_zero_is_no_time_at_all() -> None:
    drive = manet(hysteresis_s=-0.0, min_route_hold_s=0)
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
    drive.at(0.5, *way_to_the_gateway(0.5, direct=True))

    assert changes_of(drive, "n1") == [(0.0, "r1"), (0.5, GW)]


def test_the_manet_policy_keeps_its_memory_in_the_state_it_returns_and_nowhere_else() -> None:
    first, second = ManetRoutingPolicy(), ManetRoutingPolicy()
    fresh = Drive(first)
    fresh.at(0.0, *way_to_the_gateway(0.0, direct=False))
    fresh.at(2.0, *way_to_the_gateway(2.0, direct=True))
    assert vars(first) == {} and vars(second) == {}

    # Another policy, given nothing, knows nothing of the first run ...
    stranger = Drive(second)
    decided = stranger.at(2.0, *way_to_the_gateway(2.0, direct=True))
    assert [action.knob_writes[NEXT_HOP]["next_hop_node_id"] for action in decided] == [GW, GW]
    # ... and given the first run's state as the bridge hands it back, it carries the run on:
    # the shorter way has been better for two seconds and is still waited for.
    resumed = Drive(second, state=json.loads(json.dumps(fresh.state)))
    assert resumed.at(2.5, *way_to_the_gateway(2.5, direct=True)) == []
    # The first policy itself, starting a run of its own, decides as it did the first time.
    again = Drive(first)
    decided = again.at(0.0, *way_to_the_gateway(0.0, direct=False))
    assert [action.knob_writes[NEXT_HOP]["next_hop_node_id"] for action in decided] == ["r1", GW]


def test_a_missed_decision_of_the_manet_policy_changes_no_route() -> None:
    assert ManetRoutingPolicy().fallback_batch(1.0, ("node:n1",), "CONTROL_TIMEOUT_FALLBACK") == {}


# ---------------------------------------------------------------------------
# The MANET policy over changing topologies, against a search of every way
# ---------------------------------------------------------------------------


def _ways(heard: dict[str, dict[str, float]], node: str) -> list[list[str]]:
    """Every simple way from ``node`` to the gateway over the links above the floor, found by
    walking them all: a search that knows nothing of the policy."""

    def walk(so_far: list[str]) -> None:
        for neighbor, level in heard[so_far[-1]].items():
            if level < FLOOR_DBM or neighbor in so_far:
                continue
            if neighbor == GW:
                ways.append([*so_far, GW])
            else:
                walk([*so_far, neighbor])

    ways: list[list[str]] = []
    walk([node])
    return ways


def _best_way(heard: dict[str, dict[str, float]], node: str, objective: str) -> list[str] | None:
    """The best of the ways of ``node`` as the brief ranks them: by ``objective``, then by the
    identifiers along the way."""

    def rank(way: list[str]) -> tuple[Any, ...]:
        weakest = min(heard[before][after] for before, after in itertools.pairwise(way))
        if objective == "min_hops":
            return (len(way) - 1, -weakest, way)
        return (-weakest, len(way) - 1, way)

    ways = _ways(heard, node)
    return min(ways, key=rank) if ways else None


@pytest.mark.parametrize("objective", ["min_hops", "max_min_rsrp"])
def test_over_changing_topologies_the_routes_stay_sound_and_then_stand_still(
    objective: str,
) -> None:
    """Twice sixty scenes change at every decision, links appearing, fading below the
    floor and going. After each one every node holds a route exactly when it has a way to the
    gateway; each next hop is a link above the floor, and following the next hops arrives at the
    gateway without coming back to a node. Held still, the scene is settled within the two
    guards: every node is on the best of its ways and nothing more is written."""
    nodes = ("n1", "n2", "n3", "n4", "n5")
    levels = (-60.0, -85.0, -104.0, -106.0, -120.0)

    def views_of(heard: dict[str, dict[str, float]], at_s: float) -> list[SimViewSnapshot]:
        views = [
            node_view(node, at_s, heard=heard[node], linked=tuple(heard[node])) for node in nodes
        ]
        views.append(gateway(at_s))
        return views

    for seed in range(60):
        chance = random.Random(seed)

        def scene(draw: random.Random) -> dict[str, dict[str, float]]:
            return {
                node: {
                    other: draw.choice(levels)
                    for other in (*nodes, GW)
                    if other != node and draw.random() < 0.55
                }
                for node in nodes
            }

        drive = manet(objective=objective, hysteresis_s=0.3, min_route_hold_s=0.7)
        still = scene(chance)
        written_by = 0
        # What the engine holds, as an engine would come to hold it: every action's next hop.
        deployed: dict[str, Any] = {}
        for step in range(90):
            if step < 60:
                still = scene(chance)
            at_s = 0.1 * step
            written = drive.at(at_s, *views_of(still, at_s))
            if step == 80:
                written_by = len(drive.actions)
            deployed.update(
                (action.target_id[len("node:") :], action.knob_writes[NEXT_HOP]["next_hop_node_id"])
                for action in written
            )
            for node in nodes:
                way = _best_way(still, node, objective)
                hop = deployed.get(node)
                if way is None:
                    assert hop is None, (seed, at_s, node)
                    continue
                assert hop is not None and hop in still[node], (seed, at_s, node)
                assert still[node][hop] >= FLOOR_DBM, (seed, at_s, node)
                walked = [node]
                while walked[-1] != GW:
                    following = deployed[walked[-1]]
                    assert following is not None and following not in walked, (seed, at_s, walked)
                    walked.append(following)
                if step >= 80:
                    assert hop == way[1], (seed, at_s, node, way)

        assert len(drive.actions) == written_by, seed


# ---------------------------------------------------------------------------
# The policy that routes between satellites: a hand-driven run
# ---------------------------------------------------------------------------

#: The three satellites a terminal observes, and a fourth of a snapshot.
S1, S2, S3, S4 = "sat-1", "sat-2", "sat-3", "sat-4"
#: The terminal every scene of the satellite policy hands over.
UE = "ue"
#: The Feeder Station a snapshot's links lead down to.
STATION = "feeder"
#: The observables by the names the engine declares them under.
SERVING = "serving_satellite_node_id"
VISIBLE = "satellite_visible"
ELEVATION = "satellite_elevation_deg"
FEEDER_HOPS = "satellite_feeder_hops"
ROUTE_DELAY = "satellite_route_delay_s"
SNAPSHOT_KEY = "isl_edges"


def terminal_view(
    at_s: float,
    *,
    serving: str | None = S1,
    linked: tuple[str, ...] = (S1, S2, S3),
    visible: Mapping[str, Any] | None = None,
    elevation: Mapping[str, Any] | None = None,
    hops: Mapping[str, Any] | None = None,
    delay: Mapping[str, Any] | None = None,
    edges: list[Any] | None = None,
    drop: tuple[str, ...] = (),
) -> SimViewSnapshot:
    """A terminal's view as the engine writes it at ``at_s``.

    It is served by ``serving`` and linked to three satellites. Each of them is visible, stands
    at 30°, 40° and 50° and reaches a Feeder Station over 2, 1 and nought ``Inter-Satellite
    Link`` s in 30, 20 and 10 ms, unless ``visible``, ``elevation``, ``hops`` or ``delay`` say
    otherwise: a satellite one of the four maps to ``None`` is left out of that mapping, as the
    engine leaves out a satellite that reaches no station. ``edges`` is a snapshot of the links
    and ``drop`` takes whole observables out of the view.
    """
    given: dict[str, Mapping[str, Any] | None] = {
        VISIBLE: visible,
        ELEVATION: elevation,
        FEEDER_HOPS: hops,
        ROUTE_DELAY: delay,
    }
    carried: dict[str, Any] = {"roles": ["terminal"], SERVING: serving}
    for name, standing in (
        (VISIBLE, {S1: True, S2: True, S3: True}),
        (ELEVATION, {S1: 30.0, S2: 40.0, S3: 50.0}),
        (FEEDER_HOPS, {S1: 2, S2: 1, S3: 0}),
        (ROUTE_DELAY, {S1: 0.030, S2: 0.020, S3: 0.010}),
    ):
        merged = {**standing, **(given[name] or {})}
        carried[name] = {
            satellite: value for satellite, value in merged.items() if value is not None
        }
    if edges is not None:
        carried[SNAPSHOT_KEY] = edges
    for name in drop:
        del carried[name]
    return SimViewSnapshot(
        sim_time_s=at_s,
        target_id=f"node:{UE}",
        active_neighbors=linked,
        extra=carried,
    )


def edge(src_id: str, dst_id: str, delay_s: float, **rest: Any) -> dict[str, Any]:
    """One link of a snapshot, as a view carries it."""
    return {"src_id": src_id, "dst_id": dst_id, "delay_s": delay_s, "capacity_mbps": 1000.0, **rest}


#: A snapshot: ``sat-1`` is joined to ``sat-2`` over an ``Inter-Satellite Link``, and ``sat-2``
#: and ``sat-3`` each have the Feeder Station in sight.
SNAPSHOT = [
    edge(S1, S2, 0.004),
    edge(S2, S1, 0.004),
    edge(S2, STATION, 0.012),
    edge(S3, STATION, 0.010),
]

#: Three satellites that each reach a station over one link, in the same time.
ONE_HOP_EACH = {S1: 1, S2: 1, S3: 1}
SAME_DELAY = {S1: 0.020, S2: 0.020, S3: 0.020}
LEVEL = {S1: 40.0, S2: 40.0, S3: 40.0}


def isl(**params: Any) -> Drive:
    """The policy that routes between satellites, given ``params``, with nothing decided yet."""
    return Drive(IslRoutingPolicy(), params)


# ---------------------------------------------------------------------------
# The satellite policy: its declaration, and which satellite is taken
# ---------------------------------------------------------------------------


def test_the_satellite_policy_is_declared_as_a_centralized_writer_of_routing_next_hop() -> None:
    manifest = isl_routing_policy_manifest()

    assert manifest.plugin_id == "plugins_examples.isl_routing_policy"
    assert manifest.version == "1.0.0"
    assert manifest.kind is PluginKind.CONTROL_POLICY
    assert manifest.execution_mode is ControlExecutionMode.CENTRALIZED
    assert manifest.isolation is ExecutionIsolation.IN_PROCESS
    assert manifest.stage is not None and manifest.stage.stage_name == "mobility_handover"
    assert manifest.writes_knobs == (NEXT_HOP,)
    assert manifest.requires_knobs == (NEXT_HOP,)
    assert manifest.entrypoint == "plugins_examples.isl_routing_policy:IslRoutingPolicy"
    # The five observables, by the names the engine declares them under.
    assert set(manifest.requires_observables) == {
        SERVING,
        VISIBLE,
        ELEVATION,
        FEEDER_HOPS,
        ROUTE_DELAY,
    }
    engine = reference_capability_manifest()
    assert set(manifest.requires_observables) <= set(engine.observables)
    assert {knob.knob_id for knob in engine.knobs} >= set(manifest.writes_knobs)
    assert sorted(
        name
        for name in vars(IslRoutingPolicy)
        if not name.startswith("_") and callable(getattr(IslRoutingPolicy, name))
    ) == ["fallback_batch", "on_tick_batch"]
    assert not manifest.reads_blackboard_topics and not manifest.writes_blackboard_topics
    validate_against_schema(
        {"min_dwell_s": 5.0, "objective": "min_delay", "feeder_station_id": STATION},
        manifest.config_schema,
        subject="params",
    )
    unreadable: list[dict[str, Any]] = [
        {"min_dwell_s": -1.0},
        {"min_elevation_deg": 91.0},
        {"objective": "max_min_rsrp"},
        {"feeder_station_id": ""},
        {"isl_edges": []},
    ]
    for unsound in unreadable:
        with pytest.raises(SchemaValidationError):
            validate_against_schema(unsound, manifest.config_schema, subject="params")


def test_a_terminal_is_handed_to_the_satellite_with_the_fewest_feeder_hops() -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(
        0.0,
        terminal_view(
            0.0,
            delay={S1: 0.010, S2: 0.020, S3: 0.030},
            elevation={S1: 50.0, S2: 40.0, S3: 30.0},
        ),
    )

    # sat-3 has the longest route and stands lowest: its nought hops to a station decide.
    assert drive.actions == [(0.0, UE, S3)]


def test_between_satellites_of_as_many_hops_the_one_with_the_least_route_delay_is_taken() -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(
        0.0,
        terminal_view(
            0.0,
            hops=ONE_HOP_EACH,
            delay={S1: 0.030, S2: 0.010, S3: 0.020},
            elevation={S1: 50.0, S2: 30.0, S3: 40.0},
        ),
    )

    assert drive.actions == [(0.0, UE, S2)]


def test_between_satellites_of_equal_hops_and_delay_the_one_standing_highest_is_taken() -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(0.0, terminal_view(0.0, hops=ONE_HOP_EACH, delay=SAME_DELAY, elevation={S2: 60.0}))

    assert drive.actions == [(0.0, UE, S2)]


def test_between_satellites_equal_in_everything_the_one_whose_id_comes_first_is_taken() -> None:
    drive = isl(min_dwell_s=0.0)
    drive.at(
        0.0,
        terminal_view(0.0, serving=S3, hops=ONE_HOP_EACH, delay=SAME_DELAY, elevation=LEVEL),
    )
    assert drive.actions == [(0.0, UE, S1)]
    # Served by the one that ranks first, a terminal is left where it is.
    assert (
        isl(min_dwell_s=0.0).at(
            0.0,
            terminal_view(0.0, serving=S1, hops=ONE_HOP_EACH, delay=SAME_DELAY, elevation=LEVEL),
        )
        == []
    )


def test_only_a_visible_linked_satellite_above_the_floor_with_a_route_is_a_candidate() -> None:
    drive = isl(min_dwell_s=0.0)

    # sat-3 is out of sight and sat-2 stands below the floor: sat-1, which serves the
    # terminal, is the one satellite left.
    assert drive.at(0.0, terminal_view(0.0, visible={S3: False}, elevation={S2: 9.0})) == []
    # sat-3 is not linked to the terminal, and sat-2 reaches no Feeder Station.
    assert drive.at(0.5, terminal_view(0.5, linked=(S1, S2), hops={S2: None})) == []
    assert drive.actions == []
    # With sat-3 in sight and linked again it is taken.
    drive.at(1.0, terminal_view(1.0, elevation={S2: 9.0}))
    assert drive.actions == [(1.0, UE, S3)]


# ---------------------------------------------------------------------------
# The satellite policy over time
# ---------------------------------------------------------------------------


def test_a_terminal_waits_for_the_least_dwell_before_it_changes_satellite() -> None:
    drive = isl()  # a terminal stays with its satellite for 10 s before it is moved on

    for at_s in (0.0, 5.0, 9.9):
        assert drive.at(at_s, terminal_view(at_s)) == []
    found = drive.at(10.0, terminal_view(10.0))

    assert drive.actions == [(10.0, UE, S3)]
    assert "10.0 s" in found[0].reason


def test_a_handover_is_not_repeated_while_the_engine_has_not_applied_it() -> None:
    drive = isl(min_dwell_s=0.0)

    decided = [drive.at(0.2 * step, terminal_view(0.2 * step)) for step in range(6)]

    assert [len(found) for found in decided] == [1, 0, 0, 0, 0, 0]


def test_the_dwell_starts_again_with_the_new_satellite() -> None:
    drive = isl(min_dwell_s=2.0)
    moved: dict[str, Any] = dict(
        serving=S3, hops={S1: 2, S2: 0, S3: 1}, delay={S1: 0.030, S2: 0.010, S3: 0.020}
    )
    assert drive.at(0.0, terminal_view(0.0)) == []
    drive.at(2.0, terminal_view(2.0))
    # The engine has moved the terminal by 2.2 s, and sat-2 ranks first from then on.
    assert drive.at(2.2, terminal_view(2.2, **moved)) == []
    assert drive.at(4.1, terminal_view(4.1, **moved)) == []
    drive.at(4.2, terminal_view(4.2, **moved))

    assert drive.actions == [(2.0, UE, S3), (4.2, UE, S2)]


#: How the satellite serving a terminal can stop serving it, and what the reason then says.
UNSERVABLE: list[tuple[dict[str, Any], str]] = [
    ({"visible": {S1: False}}, "no longer visible"),
    ({"elevation": {S1: 3.0}}, "below 10"),
    ({"hops": {S1: None}}, "no Feeder Station"),
]


@pytest.mark.parametrize(("gone", "said"), UNSERVABLE)
def test_a_serving_satellite_that_can_no_longer_serve_is_left_at_once(
    gone: dict[str, Any], said: str
) -> None:
    """The satellite serving the terminal sets, sinks below the floor or loses its way to a
    station: the terminal is handed to the best of the others at once, whatever it owes of the
    dwell."""
    drive = isl(min_dwell_s=100.0)

    found = drive.at(0.0, terminal_view(0.0, **gone))

    assert drive.actions == [(0.0, UE, S3)]
    assert said in found[0].reason and "at once" in found[0].reason


#: Scenes in which no satellite can serve the terminal.
UNREACHED: list[dict[str, Any]] = [
    {"visible": {S1: False, S2: False, S3: False}},
    {"elevation": {S1: 1.0, S2: 1.0, S3: 1.0}},
    {"hops": {S1: None, S2: None, S3: None}},
    {"linked": ()},
]


@pytest.mark.parametrize("gone", UNREACHED)
def test_a_terminal_that_no_usable_satellite_reaches_is_left_where_it_is(
    gone: dict[str, Any],
) -> None:
    assert isl(min_dwell_s=0.0).at(0.0, terminal_view(0.0, **gone)) == []


def test_a_terminal_served_by_no_satellite_is_not_handed_over() -> None:
    drive = isl(min_dwell_s=0.0)

    assert drive.at(0.0, terminal_view(0.0, serving=None)) == []
    # Nor is a node whose view says nothing of a serving satellite.
    assert drive.at(0.5, terminal_view(0.5, drop=(SERVING,))) == []


def test_a_handover_waited_for_is_decided_afresh_once_its_satellite_is_out_of_reach() -> None:
    drive = isl(min_dwell_s=0.0)
    drive.at(0.0, terminal_view(0.0))
    assert drive.at(0.2, terminal_view(0.2)) == []

    drive.at(0.4, terminal_view(0.4, visible={S3: False}))

    assert drive.actions == [(0.0, UE, S3), (0.4, UE, S2)]


@pytest.mark.parametrize("count", [True, -1, 1.5, math.nan, math.inf, "0", None])
def test_a_feeder_hop_count_that_is_not_a_whole_number_of_hops_is_skipped(count: Any) -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(0.0, terminal_view(0.0, hops={S3: count}))

    assert drive.actions == [(0.0, UE, S2)]


@pytest.mark.parametrize("taken", [True, -0.001, math.inf, math.nan, "0.01", None])
def test_a_route_delay_that_is_not_a_finite_non_negative_time_is_skipped(taken: Any) -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(0.0, terminal_view(0.0, delay={S3: taken}))

    assert drive.actions == [(0.0, UE, S2)]


@pytest.mark.parametrize("standing", [math.nan, math.inf, "50", True, None])
def test_an_elevation_that_is_not_a_finite_angle_is_skipped(standing: Any) -> None:
    drive = isl(min_dwell_s=0.0)

    drive.at(0.0, terminal_view(0.0, elevation={S3: standing}))

    assert drive.actions == [(0.0, UE, S2)]


def test_only_what_the_view_says_is_visible_is_taken_as_visible() -> None:
    for said in (False, 1, "yes", None):
        drive = isl(min_dwell_s=0.0)
        drive.at(0.0, terminal_view(0.0, visible={S3: said}))
        assert drive.actions == [(0.0, UE, S2)], said


# ---------------------------------------------------------------------------
# The satellite policy with a snapshot of the links in the view
# ---------------------------------------------------------------------------


def test_with_a_snapshot_of_the_links_the_routes_are_solved_over_its_edges() -> None:
    """The snapshot joins sat-1 to sat-2 over an ``Inter-Satellite Link`` and gives sat-2 and
    sat-3 each the Feeder Station in sight. The route observables say the opposite of it: with a
    snapshot in the view they are not read."""
    drive = isl(min_dwell_s=0.0)

    drive.at(
        0.0,
        terminal_view(
            0.0,
            edges=SNAPSHOT,
            hops={S1: 0, S2: 2, S3: 2},
            delay={S1: 0.001, S2: 0.050, S3: 0.050},
        ),
    )

    # sat-3: nought hops and 10 ms. sat-2: nought hops and 12 ms. sat-1: one hop and 16 ms.
    assert drive.actions == [(0.0, UE, S3)]

    without_three = isl(min_dwell_s=0.0)
    without_three.at(
        0.0,
        terminal_view(0.0, edges=SNAPSHOT, visible={S3: False}, drop=(FEEDER_HOPS, ROUTE_DELAY)),
    )
    assert without_three.actions == [(0.0, UE, S2)]

    over_the_grid = isl(min_dwell_s=0.0)
    over_the_grid.at(
        0.0,
        terminal_view(
            0.0,
            serving=S2,
            linked=(S1, S2),
            edges=SNAPSHOT,
            visible={S2: False, S3: False},
            drop=(FEEDER_HOPS, ROUTE_DELAY),
        ),
    )
    # sat-2 no longer serves the terminal, and sat-1 reaches the station over the grid.
    assert over_the_grid.actions == [(0.0, UE, S1)]


def test_the_station_the_routes_end_at_is_named_or_read_from_the_snapshot() -> None:
    #: sat-3 has a way to feeder-2 alone, in 8 ms; sat-2 reaches feeder in 12 ms.
    two_stations = [
        edge(S1, S2, 0.004),
        edge(S2, S1, 0.004),
        edge(S2, STATION, 0.012),
        edge(S3, "feeder-2", 0.008),
    ]
    no_observables = (FEEDER_HOPS, ROUTE_DELAY)

    read = isl(min_dwell_s=0.0)
    read.at(0.0, terminal_view(0.0, edges=two_stations, drop=no_observables))
    assert read.actions == [(0.0, UE, S3)]

    # Towards feeder alone sat-3 reaches no station.
    named = isl(min_dwell_s=0.0, feeder_station_id=STATION)
    named.at(0.0, terminal_view(0.0, edges=two_stations, drop=no_observables))
    assert named.actions == [(0.0, UE, S2)]


def test_by_the_least_delay_the_snapshot_is_read_as_the_least_delay_of_a_route() -> None:
    #: sat-2 and sat-3 each have the station in sight; sat-3 also reaches it over sat-4, faster.
    snapshot = [
        edge(S2, STATION, 0.030),
        edge(S3, STATION, 0.020),
        edge(S3, S4, 0.004),
        edge(S4, STATION, 0.004),
    ]
    views = [
        terminal_view(0.0, linked=(S1, S2, S3), edges=snapshot, drop=(FEEDER_HOPS, ROUTE_DELAY))
    ]

    # By the fewest hops sat-3 goes straight down: nought hops in 20 ms, against sat-2's 30 ms.
    fewest = isl(min_dwell_s=0.0)
    fewest.at(0.0, *views)
    assert fewest.actions == [(0.0, UE, S3)]
    # By the least delay sat-3 goes over sat-4, one hop in 8 ms: sat-2's nought hops come
    # first.
    quickest = isl(min_dwell_s=0.0, objective="min_delay")
    quickest.at(0.0, *views)
    assert quickest.actions == [(0.0, UE, S2)]


def test_a_link_of_the_snapshot_that_is_down_is_not_taken() -> None:
    #: sat-3's Feeder Link stands down: it reaches no station, and sat-1 goes over sat-2.
    snapshot = [
        edge(S1, S2, 0.004),
        edge(S2, S1, 0.004),
        edge(S1, S3, 0.004),
        edge(S3, S1, 0.004),
        edge(S2, STATION, 0.012),
        edge(S3, STATION, 0.004, link_up=False),
    ]
    drive = isl(min_dwell_s=0.0)

    drive.at(0.0, terminal_view(0.0, edges=snapshot, drop=(FEEDER_HOPS, ROUTE_DELAY)))

    assert drive.actions == [(0.0, UE, S2)]


def test_a_snapshot_with_no_link_down_to_a_station_leaves_every_satellite_unreached() -> None:
    grid_alone = [edge(S1, S2, 0.004), edge(S2, S1, 0.004)]

    for snapshot in ([], grid_alone):
        drive = isl(min_dwell_s=0.0)
        drive.at(0.0, terminal_view(0.0, edges=snapshot, drop=(FEEDER_HOPS, ROUTE_DELAY)))
        assert drive.actions == []


def test_a_satellite_that_no_link_leaves_is_no_feeder_station() -> None:
    """sat-3 is a dead end of the snapshot: sat-1 leads to it and no link leaves it. It is a
    satellite the terminal is linked to, and where no station is named a node that the links
    lead to and none leaves is a Feeder Station only if it is no satellite. So sat-3 reaches no
    station, and a terminal served by sat-2 — which has the Feeder Link — stays with it: it is
    not handed to sat-3 as to a satellite nought Inter-Satellite Links from a station."""
    snapshot = [
        edge(S1, S2, 0.004),
        edge(S2, S1, 0.004),
        edge(S2, STATION, 0.012),
        edge(S1, S3, 0.004),
    ]
    no_observables = (FEEDER_HOPS, ROUTE_DELAY)

    stays = isl(min_dwell_s=0.0)
    stays.at(0.0, terminal_view(0.0, serving=S2, edges=snapshot, drop=no_observables))
    assert stays.actions == []

    # Served by the dead end itself, the terminal is handed to sat-2 at once.
    dead_end = isl(min_dwell_s=100.0)
    found = dead_end.at(0.0, terminal_view(0.0, serving=S3, edges=snapshot, drop=no_observables))
    assert dead_end.actions == [(0.0, UE, S2)]
    assert "no Feeder Station" in found[0].reason


def test_over_a_snapshot_of_the_grid_alone_no_satellite_reaches_a_feeder_station() -> None:
    """The snapshot holds ``Inter-Satellite Link`` s alone, and sat-3 is where they end. It is
    no Feeder Station, so no satellite reaches one and the terminal is left where it is."""
    grid_alone = [edge(S2, S3, 0.004), edge(S1, S2, 0.004), edge(S2, S1, 0.004)]

    for serving in (S1, S2, S3):
        drive = isl(min_dwell_s=0.0)
        drive.at(
            0.0,
            terminal_view(0.0, serving=serving, edges=grid_alone, drop=(FEEDER_HOPS, ROUTE_DELAY)),
        )
        assert drive.actions == [], serving


def test_a_satellite_named_as_the_station_reaches_no_station_of_its_own() -> None:
    """A station named in the parameters is kept as the station, whatever node it names. The
    route from a node to itself crosses no link, so it is never read as a way down to a
    station: served by the satellite so named, the terminal is handed to the satellite that
    leads to it."""
    snapshot = [edge(S1, S3, 0.004)]
    drive = isl(min_dwell_s=100.0, feeder_station_id=S3)

    found = drive.at(
        0.0,
        terminal_view(
            0.0,
            serving=S3,
            linked=(S1, S3),
            edges=snapshot,
            drop=(FEEDER_HOPS, ROUTE_DELAY),
        ),
    )

    assert drive.actions == [(0.0, UE, S1)]
    assert "no Feeder Station" in found[0].reason


#: Snapshots that are no list of sound links, each unsound in one way.
UNSOUND: list[Any] = [
    STATION,
    {S1: STATION},
    "sat-1 -> sat-2",
    [STATION],
    [{"src_id": S1, "dst_id": STATION}],
    [{**edge(S1, STATION, 0.1), "hops": 1}],
    [edge("", STATION, 0.1)],
    [{"src_id": 7, "dst_id": STATION, "delay_s": 0.1, "capacity_mbps": 1.0}],
    [edge(S1, STATION, -0.1)],
    [edge(S1, STATION, math.nan)],
    [edge(S1, STATION, True)],
    [edge(S1, STATION, 0.1, capacity_mbps=-1.0)],
    [edge(S1, STATION, 0.1, link_up=1)],
]


@pytest.mark.parametrize("snapshot", UNSOUND)
def test_a_snapshot_that_is_no_list_of_sound_links_is_refused(snapshot: Any) -> None:
    drive = isl(min_dwell_s=0.0)

    with pytest.raises(SchemaValidationError) as refused:
        drive.at(0.0, terminal_view(0.0, edges=snapshot))

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == "invalid_isl_edges"
    assert drive.actions == []


def test_the_handover_does_not_depend_on_the_order_the_satellites_are_named_in() -> None:
    def scene(at_s: float, *, backwards: bool) -> SimViewSnapshot:
        mappings: dict[str, dict[str, Any]] = {
            VISIBLE: {S1: True, S2: True, S3: True},
            ELEVATION: {S1: 40.0, S2: 40.0, S3: 40.0},
            FEEDER_HOPS: {S1: 1, S2: 1, S3: 1},
            ROUTE_DELAY: {S1: 0.020, S2: 0.020, S3: 0.020},
        }
        if backwards:
            mappings = {
                name: dict(reversed(list(table.items())))
                for name, table in reversed(list(mappings.items()))
            }
        return SimViewSnapshot(
            sim_time_s=at_s,
            target_id=f"node:{UE}",
            active_neighbors=(S3, S2, S1) if backwards else (S1, S2, S3),
            extra={"roles": ["terminal"], SERVING: S3, **mappings},
        )

    first = isl(min_dwell_s=0.0)
    ahead = first.at(0.0, scene(0.0, backwards=False))
    other = isl(min_dwell_s=0.0)
    backwards = other.at(0.0, scene(0.0, backwards=True))

    assert len(ahead) == 1 and ahead[0].knob_writes[NEXT_HOP]["next_hop_node_id"] == S1
    assert ahead == backwards
    assert json.dumps(first.state, sort_keys=True) == json.dumps(other.state, sort_keys=True)


# ---------------------------------------------------------------------------
# What the satellite policy refuses, and what both policies keep
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"min_dwell_s": -1.0}, "min_dwell_s"),
        ({"min_dwell_s": math.nan}, "min_dwell_s"),
        ({"min_dwell_s": math.inf}, "min_dwell_s"),
        ({"min_dwell_s": True}, "min_dwell_s"),
        ({"min_dwell_s": "10"}, "min_dwell_s"),
        ({"min_elevation_deg": -0.5}, "min_elevation_deg"),
        ({"min_elevation_deg": 91.0}, "min_elevation_deg"),
        ({"min_elevation_deg": math.nan}, "min_elevation_deg"),
        ({"min_elevation_deg": "10"}, "min_elevation_deg"),
        ({"objective": "max_min_rsrp"}, "objective"),
        ({"objective": 1}, "objective"),
        ({"feeder_station_id": ""}, "feeder_station_id"),
        ({"feeder_station_id": 3}, "feeder_station_id"),
        ({"destination_node_id": ""}, "destination_node_id"),
        ({"destination_node_id": 4}, "destination_node_id"),
    ],
)
def test_a_parameter_the_satellite_policy_cannot_read_is_refused_as_a_schema_error(
    params: dict[str, Any], parameter: str
) -> None:
    drive = isl(**params)

    with pytest.raises(SchemaValidationError) as refused:
        drive.at(0.0, terminal_view(0.0))

    assert refused.value.http_status == 400
    assert refused.value.details == {"reason": "invalid_parameter", "parameter": parameter}
    assert drive.actions == [] and drive.state == {}


def test_the_satellite_policy_takes_the_ends_of_its_bounds() -> None:
    at_the_top = isl(min_dwell_s=-0.0, min_elevation_deg=90.0)
    at_the_top.at(0.0, terminal_view(0.0, elevation={S3: 90.0, S2: 50.0, S1: 40.0}))
    no_floor = isl(min_dwell_s=0.0, min_elevation_deg=0.0)
    no_floor.at(0.5, terminal_view(0.5, elevation={S3: 2.0, S2: 50.0, S1: 40.0}))

    # A satellite standing exactly at the floor of 90 degrees is taken ...
    assert at_the_top.actions == [(0.0, UE, S3)]
    # ... and with no floor on elevation, so is one standing at 2 degrees.
    assert no_floor.actions == [(0.5, UE, S3)]


def test_a_handover_redirects_every_destination_or_the_one_named() -> None:
    drive = isl(min_dwell_s=0.0)

    found = drive.at(0.0, terminal_view(0.0))

    assert found[0].target_id == f"node:{UE}"
    assert found[0].knob_writes[NEXT_HOP] == {
        "dst_node_id": "*",
        "next_hop_node_id": S3,
        "reason": found[0].reason,
    }
    assert S3 in found[0].reason and S1 in found[0].reason
    named = isl(min_dwell_s=0.0, destination_node_id="core")
    found = named.at(0.0, terminal_view(0.0))
    assert found[0].knob_writes[NEXT_HOP]["dst_node_id"] == "core"


def test_the_satellite_policy_keeps_its_memory_in_the_state_it_returns_and_nowhere_else() -> None:
    first, second = IslRoutingPolicy(), IslRoutingPolicy()
    params = {"min_dwell_s": 0.0}
    fresh = Drive(first, params)
    fresh.at(0.0, terminal_view(0.0))
    assert vars(first) == {} and vars(second) == {}

    # Another policy, given the first run's state as the bridge hands it back, carries the run
    # on: the handover decided at 0 s is still waited for and is not decided again ...
    resumed = Drive(second, params, json.loads(json.dumps(fresh.state)))
    assert resumed.at(0.2, terminal_view(0.2)) == []
    # ... where one given nothing decides it afresh.
    assert len(Drive(second, params).at(0.2, terminal_view(0.2))) == 1
    # The first policy itself, starting a run of its own, decides as it did the first time.
    assert len(Drive(first, params).at(0.0, terminal_view(0.0))) == 1


def test_a_missed_decision_of_the_satellite_policy_changes_no_satellite() -> None:
    decided = IslRoutingPolicy().fallback_batch(1.0, (f"node:{UE}",), "CONTROL_TIMEOUT_FALLBACK")

    assert decided == {}


def test_the_policies_read_no_clock_and_draw_no_random_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*args: Any, **keywords: Any) -> Any:
        raise AssertionError("the policies have no use for a clock or a random number")

    monkeypatch.setattr(time, "time", refuse)
    monkeypatch.setattr(time, "time_ns", refuse)
    for name in ("random", "uniform", "gauss", "choice", "randint"):
        monkeypatch.setattr(random, name, refuse)

    drive = manet()
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
    satellites = isl(min_dwell_s=0.0)
    satellites.at(0.0, terminal_view(0.0, edges=SNAPSHOT))

    assert len(drive.actions) == 2
    assert satellites.actions == [(0.0, UE, S3)]


def test_the_policies_write_nothing_into_the_tables_of_their_modules() -> None:
    def tables(module: ModuleType) -> dict[str, Any]:
        return {
            name: copy.deepcopy(value)
            for name, value in vars(module).items()
            if isinstance(value, (dict, list, set, bytearray)) and not name.startswith("__")
        }

    before = {module: tables(module) for module in (manet_routing, isl_routing_policy)}

    drive = manet()
    drive.at(0.0, *way_to_the_gateway(0.0, direct=False))
    drive.at(1.0, node_view("n1", 1.0), gateway(1.0))
    satellites = isl(min_dwell_s=0.0)
    satellites.at(0.0, terminal_view(0.0, edges=SNAPSHOT))
    satellites.at(0.2, terminal_view(0.2, visible={S3: False}))

    assert {module: tables(module) for module in before} == before


def test_what_the_policies_return_crosses_the_control_bridge_and_the_knob_schema() -> None:
    """The control bridge rebuilds what a policy returns from JSON and the engine checks every
    value written to a knob against its schema before a run takes it: what the two policies
    write — a route, a cleared route and a satellite — passes both."""
    schema = next(
        knob.value_json_schema
        for knob in reference_capability_manifest().knobs
        if knob.knob_id == NEXT_HOP
    )

    def crosses(
        policy: Any, params: dict[str, Any], views: list[SimViewSnapshot], state: dict[str, Any]
    ) -> tuple[list[ControlAction], dict[str, Any]]:
        by_target = {view.target_id: view for view in views}
        at_s = views[0].sim_time_s
        actions, states, blackboard = policy.on_tick_batch(
            at_s,
            by_target,
            {CENTRALIZED_STATE_KEY: state},
            _EMPTY_BLACKBOARD,
            {CENTRALIZED_STATE_KEY: _NEUTRAL_RNG},
            params,
        )
        request = TickBatchRequest(
            request_id=f"routing:{at_s:.9f}:0",
            run_id="run",
            instance_id="routing",
            plugin_id=type(policy).__name__,
            plugin_version="1.0.0",
            stage_name="mobility_handover",
            execution_mode=ControlExecutionMode.CENTRALIZED,
            sim_time_s=at_s,
            target_views=by_target,
        )
        response = make_tick_response(request, actions, states, blackboard)
        assert set(response.actions_by_target) == set(actions)
        assert list(response.updated_states_by_target) == [CENTRALIZED_STATE_KEY]
        for action in response.actions_by_target.values():
            assert set(action.knob_writes) == {NEXT_HOP}
            validate_against_schema(action.knob_writes[NEXT_HOP], schema, subject="value")
        kept = dict(response.updated_states_by_target[CENTRALIZED_STATE_KEY])
        return list(response.actions_by_target.values()), kept

    routed, state = crosses(ManetRoutingPolicy(), {}, way_to_the_gateway(0.0, direct=False), {})
    cleared, _ = crosses(
        ManetRoutingPolicy(), {}, [node_view("n1", 1.0), node_view("r1", 1.0), gateway(1.0)], state
    )
    handed, _ = crosses(
        IslRoutingPolicy(),
        {"min_dwell_s": 0.0},
        [terminal_view(0.0, edges=SNAPSHOT)],
        {},
    )

    assert [action.knob_writes[NEXT_HOP]["next_hop_node_id"] for action in routed] == ["r1", GW]
    assert [action.knob_writes[NEXT_HOP]["next_hop_node_id"] for action in cleared] == [None, None]
    assert [action.knob_writes[NEXT_HOP]["next_hop_node_id"] for action in handed] == [S3]
