"""3GPP Event A3 handover: ``plugins_examples.handover_a3.HandoverA3Policy`` (seams S1 and S2).

The policy is first driven by hand through the ``ControlPolicyPlugin`` contract, with views shaped
as the engine writes them, and then run for real: compiled into a plan, run by the control bridge
on the reference engine, and checked against the packets that reached the core.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest
from test_engine_and_golden_phy.support import knob_commit, node_target, read_events, read_trace

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    PluginKind,
    ScheduledKnobCommit,
    SimViewSnapshot,
)
from wsim.contracts.protocols import ReadOnlyBlackboard, SimulationEngineAdapter
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import CENTRALIZED_STATE_KEY, TickBatchedControlBridge, run_simulation
from wsim.store import SqliteArtifactStore

from .support import compile_plan, prepared, registry, store_plan, two_cell_scenario, view_of

NEXT_HOP = "routing.next_hop"
UE = "node:ue"


def terminal_view(
    *,
    serving: str | None,
    rsrp: Mapping[str, float],
    at_s: float,
    linked: tuple[str, ...] = ("bs1", "bs2"),
) -> SimViewSnapshot:
    """A terminal's view as the engine writes it: the serving station, what it hears and the
    stations it is linked to (so that it can be handed over to them)."""
    return SimViewSnapshot(
        sim_time_s=at_s,
        target_id=UE,
        active_neighbors=linked,
        extra={
            "roles": ["terminal"],
            "serving_node_id": serving,
            "neighbor_rsrp_dbm": dict(rsrp),
            "neighbor_rsrq_db": {station: value - 6.0 for station, value in rsrp.items()},
            "handover_count": 0,
            "node_enabled": True,
        },
    )


@dataclass
class Drive:
    """A hand-driven run of the policy: every batch it was given and every action it returned."""

    policy: Any
    params: dict[str, Any] = field(default_factory=dict)
    views: dict[float, SimViewSnapshot] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    actions: list[tuple[float, ControlAction]] = field(default_factory=list)

    def at(self, at_s: float, view: SimViewSnapshot) -> list[ControlAction]:
        actions, states, _ = self.policy.on_tick_batch(
            at_s,
            {UE: view},
            {CENTRALIZED_STATE_KEY: self.state},
            _EMPTY_BLACKBOARD,
            {CENTRALIZED_STATE_KEY: _NEUTRAL_RNG},
            self.params,
        )
        self.state = states[CENTRALIZED_STATE_KEY]
        found = [actions[UE]] if UE in actions else []
        self.actions.extend((at_s, action) for action in found)
        return found


@dataclass(frozen=True)
class _EmptyBlackboard:
    def get(self, target_id: str, topic: str, default: Any = None) -> Any:
        return default

    def snapshot(self) -> dict[str, Any]:
        return {}


@dataclass(frozen=True)
class _NoDraws:
    stream_id = "handover-a3-test"

    def random(self) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def uniform(self, low: float, high: float) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def gauss(self, mu: float, sigma: float) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def integers(self, low: int, high: int) -> int:
        raise AssertionError("the A3 policy has no use for a random number")

    def fork(self, sub_key: str) -> DeterministicRng:
        raise AssertionError("the A3 policy has no use for a random number")


_EMPTY_BLACKBOARD: ReadOnlyBlackboard = _EmptyBlackboard()
_NEUTRAL_RNG: DeterministicRng = _NoDraws()


def handover_targets(actions: list[tuple[float, ControlAction]]) -> list[tuple[float, str]]:
    """``(when decided, which station)`` of every handover action."""
    return [(at_s, action.knob_writes[NEXT_HOP]["next_hop_node_id"]) for at_s, action in actions]


def policy() -> Any:
    return HandoverA3Policy()


def test_the_policy_is_declared_as_a_centralized_writer_of_routing_next_hop_in_its_own_stage() -> (
    None
):
    manifest = handover_a3_manifest()

    assert manifest.plugin_id == "plugins_examples.handover_a3"
    assert manifest.version == "1.0.0"
    assert manifest.kind is PluginKind.CONTROL_POLICY
    assert manifest.execution_mode is ControlExecutionMode.CENTRALIZED
    assert manifest.writes_knobs == (NEXT_HOP,)
    assert manifest.stage is not None and manifest.stage.stage_name == "mobility_handover"
    assert set(manifest.requires_observables) == {"neighbor_rsrp_dbm", "serving_node_id"}
    assert manifest.entrypoint == "plugins_examples.handover_a3:HandoverA3Policy"
    # The engine publishes what the policy reads and lets it write what it declares.
    engine = reference_capability_manifest()
    assert set(manifest.requires_observables) <= set(engine.observables)
    assert set(manifest.writes_knobs) <= {knob.knob_id for knob in engine.knobs}


def test_a_neighbour_within_the_hysteresis_of_the_serving_station_never_triggers_a_handover() -> (
    None
):
    drive = Drive(policy())

    for step in range(30):  # 6 s, far longer than the time to trigger
        drive.at(
            0.2 * step,
            terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": -78.0}, at_s=0.2 * step),
        )

    assert drive.actions == []


def test_a_handover_waits_for_the_neighbour_to_be_better_for_the_time_to_trigger() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 1.0})

    for step in range(8):
        drive.at(
            0.2 * step,
            terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": -75.0}, at_s=0.2 * step),
        )

    assert handover_targets(drive.actions) == [(1.0, "bs2")]


def test_the_time_to_trigger_restarts_whenever_the_condition_stops_holding() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 1.0})
    strong = {"bs1": -80.0, "bs2": -75.0}
    weak = {"bs1": -80.0, "bs2": -78.0}

    for step in range(12):  # holds 0.6 s, drops out for 0.6 s, then holds again from 1.2 s
        rsrp = strong if step not in (3, 4, 5) else weak
        drive.at(0.2 * step, terminal_view(serving="bs1", rsrp=rsrp, at_s=0.2 * step))

    assert handover_targets(drive.actions) == [(2.2, "bs2")]


def test_a_handover_action_redirects_the_terminal_to_the_new_station() -> None:
    drive = Drive(
        policy(), {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0, "destination_node_id": "g0"}
    )
    rsrp = {"bs1": -80.0, "bs2": -75.0}

    actions = []
    for step in range(3):  # decided once the neighbour has been better for 0.4 s
        actions += drive.at(0.2 * step, terminal_view(serving="bs1", rsrp=rsrp, at_s=0.2 * step))

    assert len(actions) == 1
    action = actions[0]
    assert action.target_id == UE
    assert action.knob_writes == {
        NEXT_HOP: {
            "dst_node_id": "g0",
            "next_hop_node_id": "bs2",
            "reason": action.knob_writes[NEXT_HOP]["reason"],
        }
    }
    assert "bs2" in action.reason and "A3" in action.reason


def test_a_handover_is_not_repeated_while_the_engine_has_not_yet_applied_it() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
    rsrp = {"bs1": -80.0, "bs2": -75.0}

    decided = [
        drive.at(0.2 * step, terminal_view(serving="bs1", rsrp=rsrp, at_s=0.2 * step))
        for step in range(6)
    ]

    assert [len(found) for found in decided] == [1, 0, 0, 0, 0, 0]


def test_the_time_of_stay_guards_against_ping_pong() -> None:
    """A terminal handed over at 1.0 s sees the other station become better again right away. It
    is not handed back until it has stayed with the new station for ``min_time_of_stay_s``."""
    drive = Drive(policy(), {"time_to_trigger_s": 1.0, "min_time_of_stay_s": 3.0})
    towards_two = {"bs1": -80.0, "bs2": -75.0}
    towards_one = {"bs1": -75.0, "bs2": -80.0}
    # Event A3 for bs2 holds from the start: the first handover waits only for the time of stay,
    # 3.0 s. The engine has applied it by 3.2 s, from when the terminal is seen with bs2 and
    # Event A3 for bs1 holds without interruption.
    for step in range(35):
        at_s = 0.2 * step
        if at_s < 3.2:
            drive.at(at_s, terminal_view(serving="bs1", rsrp=towards_two, at_s=at_s))
        else:
            drive.at(at_s, terminal_view(serving="bs2", rsrp=towards_one, at_s=at_s))

    # The way back would be due at 4.2 s; it waits for the terminal's time of stay with bs2.
    assert handover_targets(drive.actions) == [(3.0, "bs2"), (6.2, "bs1")]


def test_a_station_that_went_silent_hands_the_terminal_over_at_once() -> None:
    """The serving station is switched off: it is no longer heard. The terminal is handed to the
    best neighbour at the next decision, without waiting for the time to trigger or the time of
    stay."""
    drive = Drive(policy(), {"time_to_trigger_s": 5.0, "min_time_of_stay_s": 5.0})
    for step in range(3):
        drive.at(
            0.2 * step,
            terminal_view(serving="bs2", rsrp={"bs1": -77.0, "bs2": -75.0}, at_s=0.2 * step),
        )

    found = drive.at(0.6, terminal_view(serving="bs2", rsrp={"bs1": -77.0}, at_s=0.6))

    assert handover_targets(drive.actions) == [(0.6, "bs1")]
    assert found and "silent" in found[0].reason


def test_a_neighbour_too_weak_to_be_worth_joining_is_never_a_target() -> None:
    drive = Drive(
        policy(),
        {"time_to_trigger_s": 0.2, "min_time_of_stay_s": 0.0, "min_target_rsrp_dbm": -100.0},
    )

    for step in range(5):
        drive.at(
            0.2 * step,
            terminal_view(serving="bs1", rsrp={"bs1": -110.0, "bs2": -105.0}, at_s=0.2 * step),
        )

    assert drive.actions == []


def test_a_station_the_terminal_has_no_logical_link_to_is_not_a_handover_target() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.2, "min_time_of_stay_s": 0.0})

    for step in range(4):
        drive.at(
            0.2 * step,
            terminal_view(
                serving="bs1",
                rsrp={"bs1": -80.0, "bs2": -70.0, "g0": -60.0},
                at_s=0.2 * step,
                linked=("bs1", "bs2"),
            ),
        )

    assert handover_targets(drive.actions) == [(0.2, "bs2")]


def test_the_strongest_of_the_neighbours_is_chosen() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
    view = terminal_view(
        serving="bs1",
        rsrp={"bs1": -80.0, "bs2": -72.0, "bs3": -69.0, "bs4": -69.0},
        at_s=0.0,
        linked=("bs1", "bs2", "bs3", "bs4"),
    )

    found = drive.at(0.0, view)

    assert handover_targets([(0.0, found[0])]) == [(0.0, "bs3")]


def test_the_policy_keeps_its_memory_in_the_state_it_returns_and_nowhere_else() -> None:
    first, second = policy(), policy()
    view = terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": -75.0}, at_s=0.0)
    fresh = Drive(first, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    before = {name: getattr(first, name) for name in vars(first)}

    fresh.at(0.0, view)
    # A second policy, and the first one given the state of a run that never happened, know
    # nothing about the first run.
    assert {name: getattr(first, name) for name in vars(first)} == before
    other = Drive(second, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    assert (
        other.at(0.4, terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": -75.0}, at_s=0.4))
        == []
    )
    # The same policy object, starting a run of its own, decides as it did the first time.
    again = Drive(first, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    assert again.at(0.0, view) == []
    assert len(again.at(0.4, view.model_copy(update={"sim_time_s": 0.4}))) == 1


def test_without_a_destination_every_destination_of_the_terminal_is_redirected() -> None:
    """A handover moves all of a terminal's traffic. With no ``destination_node_id`` and no single
    gateway in view to name, the override names every destination."""
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    found = drive.at(0.0, terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": -75.0}, at_s=0.0))

    assert found[0].knob_writes[NEXT_HOP]["dst_node_id"] == "*"


def test_a_missed_decision_changes_nothing() -> None:
    assert policy().fallback_batch(1.0, (UE,), "CONTROL_TIMEOUT_FALLBACK") == {}


# -- end to end ------------------------------------------------------------------------------------

POLICY_KEY = ("plugins_examples.handover_a3", "1.0.0")


def plan_with_policy(spec: Any) -> Any:
    return compile_plan(spec, plugins=registry(handover_a3_manifest()))


def bridge_for(spec: Any) -> TickBatchedControlBridge:
    return TickBatchedControlBridge(
        plan_with_policy(spec), registry(handover_a3_manifest()), plugins={POLICY_KEY: policy()}
    )


def run_with_hook(store: SqliteArtifactStore, spec: Any, hook: Any = None) -> Any:
    plan = store_plan(plan_with_policy(spec), store)
    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook)


def a3_starts_at_s(*, hysteresis_db: float = 3.0, exponent: float = 3.0) -> float:
    """When the driving terminal first hears ``bs2`` ``hysteresis_db`` stronger than ``bs1``.

    Both stations stand 20 m high and the terminal 1.5 m, so the margin is set by the ratio of
    the two distances; the position along the road where it reaches the hysteresis is found by
    bisection, and the terminal covers the road at 40 m/s from ``x = 40`` m.
    """

    def margin_db(x_m: float) -> float:
        here = math.hypot(x_m, 18.5)
        there = math.hypot(200.0 - x_m, 18.5)
        return 10.0 * exponent * math.log10(here / there)

    low, high = 100.0, 200.0  # the margin is 0 dB at x = 100 m and grows towards bs2
    for _ in range(80):
        middle = (low + high) / 2.0
        if margin_db(middle) < hysteresis_db:
            low = middle
        else:
            high = middle
    return (low - 40.0) / 40.0


def handovers_of(store: SqliteArtifactStore, manifest: Any) -> list[tuple[float, str, str, str]]:
    """``(when, from, to, reason)`` of every ``Cell Handover`` the engine traced."""
    events = [event for event in read_events(manifest, store) if event.event_kind == "handover"]
    return [
        (
            event.sim_time_s,
            event.payload["previous_station_id"],
            event.payload["target_station_id"],
            event.payload["reason"],
        )
        for event in events
    ]


@dataclass
class EditingHook:
    """The control bridge, with knob commits of the test's own added at given decision instants."""

    bridge: TickBatchedControlBridge
    edits: dict[float, list[ScheduledKnobCommit]] = field(default_factory=dict)

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        return self.bridge.next_decision_time(after_s, duration_s)

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        decided = self.bridge.execute_decision_point(sim_time_s, engine)
        extra = [
            commit.model_copy(update={"apply_at_s": sim_time_s})
            for commit in self.edits.get(sim_time_s, ())
        ]
        return [*decided, *extra]

    def replay_entries(self) -> list[Any]:
        return self.bridge.replay_entries()

    def close(self) -> None:
        self.bridge.close()


def first_hops(records: list[Any]) -> list[tuple[float, str]]:
    """``(when, which station)`` of every hop the terminal itself sent."""
    return [
        (record.sim_time_s, record.dst_node_id)
        for record in records
        if record.src_node_id == "ue" and record.lineage.hop_id == 0
    ]


def test_a_terminal_driving_into_the_next_cell_is_handed_over_once_a3_has_held_for_the_trigger_time(
    store: SqliteArtifactStore,
) -> None:
    trigger_s = 1.0
    spec = two_cell_scenario(duration_s=4.0, policy_params={"time_to_trigger_s": trigger_s})
    hook = EditingHook(bridge=bridge_for(spec))

    manifest = run_with_hook(store, spec, hook)
    records = list(read_trace(manifest, store))
    handovers = handovers_of(store, manifest)

    assert [(previous, target) for _, previous, target, _ in handovers] == [("bs1", "bs2")]
    moment = handovers[0][0]
    # Not before the neighbour has been 3 dB stronger than the serving station for 1 s, and
    # within one decision period and one frame after.
    entered = a3_starts_at_s()
    assert entered + trigger_s - 1e-6 <= moment <= entered + trigger_s + 0.2 + 0.011
    assert "A3" in handovers[0][3]
    # Before the handover every packet of the terminal went to bs1, after it every one to bs2 ...
    hops = first_hops(records)
    assert {station for at_s, station in hops if at_s < moment - 1e-9} == {"bs1"}
    assert {station for at_s, station in hops if at_s > moment + 0.02} == {"bs2"}
    assert any(at_s < moment - 1e-9 for at_s, _ in hops) and any(
        at_s > moment + 0.02 for at_s, _ in hops
    )
    # ... and the packets sent after it reached the core over bs2 and none other.
    onwards = [
        (record.src_node_id, record.dst_node_id)
        for record in records
        if record.lineage.hop_id == 1 and record.delivered_hop and record.sim_time_s > moment + 0.02
    ]
    assert onwards and set(onwards) == {("bs2", "g0")}
    assert manifest.metrics_summary.total_hop_successes > 0
    decided = [entry.actions for entry in hook.replay_entries() if entry.actions]
    assert len(decided) == 1 and decided[0][0].target_id == UE


def test_without_the_policy_a_terminal_stays_with_the_station_its_links_name_first() -> None:
    adapter = prepared(two_cell_scenario(policy=False))

    adapter.step_until(4.0)

    assert {
        station for _, station in first_hops(list(adapter.collect_results().packet_records))
    } == {"bs1"}
    assert view_of(adapter, "ue").extra["handover_count"] == 0
    assert adapter.handovers() == ()


def test_a_larger_hysteresis_delays_the_handover(store: SqliteArtifactStore) -> None:
    def moment_of(hysteresis_db: float) -> float:
        spec = two_cell_scenario(duration_s=5.0, policy_params={"hysteresis_db": hysteresis_db})
        manifest = run_with_hook(store, spec, EditingHook(bridge=bridge_for(spec)))
        (handover,) = handovers_of(store, manifest)
        return handover[0]

    small, large = moment_of(1.0), moment_of(6.0)

    assert small < large
    assert large == pytest.approx(a3_starts_at_s(hysteresis_db=6.0) + 1.0, abs=0.22)


def test_a_terminal_that_shuttles_along_the_cell_edge_is_not_handed_straight_back(
    store: SqliteArtifactStore,
) -> None:
    """The terminal shuttles between the cells, 3 s each way. Its station changes only when Event
    A3 has held for the trigger time and it has been with its station for ``min_time_of_stay_s``.

    bs2 is the better station from 1.8 s, and the first handover follows at 3.0 s, when the
    terminal has been with bs1 for the time of stay. On the way back bs1 has been better for a
    second by 5.8 s; the terminal is handed back only at 6.2 s, once it has stayed with bs2 for
    that time. A third handover, to bs2 again, follows the same rule at 9.4 s.
    """
    stay_s = 3.0
    spec = two_cell_scenario(
        duration_s=10.0,
        rate_pps=60.0,
        closed_loop=True,
        policy_params={"min_time_of_stay_s": stay_s},
    )

    manifest = run_with_hook(store, spec, EditingHook(bridge=bridge_for(spec)))

    handovers = handovers_of(store, manifest)
    assert [(previous, target) for _, previous, target, _ in handovers] == [
        ("bs1", "bs2"),
        ("bs2", "bs1"),
        ("bs1", "bs2"),
    ]
    times = [moment for moment, _, _, _ in handovers]
    assert times == pytest.approx([3.0, 6.2, 9.4], abs=0.05)
    assert all(
        later - earlier >= stay_s - 1e-6 for earlier, later in zip(times, times[1:], strict=False)
    )


def test_a_terminal_whose_station_is_switched_off_is_handed_over_at_once(
    store: SqliteArtifactStore,
) -> None:
    spec = two_cell_scenario(
        speed_mps=0.0, policy_params={"time_to_trigger_s": 1.0, "min_time_of_stay_s": 1.0}
    )
    hook = EditingHook(
        bridge=bridge_for(spec),
        edits={2.0: [knob_commit(node_target("bs1"), "node.enabled", False, apply_at_s=2.0)]},
    )

    manifest = run_with_hook(store, spec, hook)
    records = list(read_trace(manifest, store))

    (handover,) = handovers_of(store, manifest)
    moment, previous, target, reason = handover
    assert (previous, target) == ("bs1", "bs2")
    assert "silent" in reason
    # One decision after the station went off, and one frame for the action to take effect: far
    # short of the second the trigger time would otherwise make it wait.
    assert 2.2 <= moment <= 2.2 + 0.011
    after = [station for at_s, station in first_hops(records) if at_s > 2.25]
    assert after and set(after) == {"bs2"}


def test_a_scenario_binding_the_policy_compiles_and_gives_it_the_terminal_routing() -> None:
    plan = plan_with_policy(two_cell_scenario())

    assert plan.scoped_knob_owners["node:ue::routing.next_hop"] == "handover"
    assert plan.scoped_knob_owners["node:bs1::routing.next_hop"] == "handover"
    assert "mobility_handover" in [slot.stage_name for slot in plan.control_dag]


def test_a_policy_instance_can_be_loaded_from_its_entrypoint() -> None:
    from wsim.runtime import load_entrypoint

    loaded = load_entrypoint("plugins_examples.handover_a3:HandoverA3Policy")

    assert callable(loaded.on_tick_batch)
    assert callable(loaded.fallback_batch)
