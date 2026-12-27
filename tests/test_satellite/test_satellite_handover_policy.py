"""The handover between satellites: ``plugins_examples.handover_satellite.SatelliteHandoverPolicy``
(ADR-0015, "Beams"; Q32).

The policy is first driven by hand through the ``ControlPolicyPlugin`` contract, with views shaped
as the engine writes them, and then run for real: compiled into a plan, run by the control bridge
on the reference engine, and read from its trace and its results.

The rules are the owner's answer to Q32: a terminal changes to another satellite by received
power, with a floor on elevation, a hysteresis, a time to trigger and a least time of stay, and an
option to prefer the higher satellite. A change of beam is not the policy's: it follows the
terminal's place and is counted apart.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile
from test_engine_ref_twin.support import handover_a3_binding

from plugins_examples import official_manifests
from plugins_examples.handover_a3 import handover_a3_manifest
from plugins_examples.handover_satellite import (
    SatelliteHandoverPolicy,
    satellite_handover_manifest,
)
from test_satellite.support import S_BAND, TEST_CONSTELLATION_REF, satellite_node
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    ExecutionIsolation,
    LinkRole,
    NodeRole,
    PluginKind,
    PluginManifest,
    ScenarioSpec,
    SchemaValidationError,
    SimViewSnapshot,
    SingleWriterConflictError,
    TriggerKind,
    TriggerPolicy,
    TriggerPolicyViolationError,
)
from wsim.contracts.constellation import Constellation
from wsim.contracts.models import BuildPlan
from wsim.contracts.protocols import ReadOnlyBlackboard
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adapter import DEFAULT_COUPLING_REFRESH_INTERVAL_S as REFRESH_S
from wsim.runtime import CENTRALIZED_STATE_KEY, TickBatchedControlBridge, load_entrypoint
from wsim.scheduler import official_plugins

NEXT_HOP = "routing.next_hop"
UE = "node:ue"
S1, S2, S3 = "sat-1", "sat-2", "sat-3"
MANIFEST = satellite_handover_manifest()
KEY = (MANIFEST.plugin_id, MANIFEST.version)
INSTANCE = "satellite-handover"


# ---------------------------------------------------------------------------
# A hand-driven run of the policy
# ---------------------------------------------------------------------------


def view(
    at_s: float,
    *,
    serving: str | None = S1,
    power: dict[str, float],
    elevation: dict[str, float] | None = None,
    visible: dict[str, bool] | None = None,
    linked: tuple[str, ...] = (S1, S2),
) -> SimViewSnapshot:
    """A terminal's view as the engine writes it at ``at_s``.

    ``power`` is what the terminal receives from each satellite whose beams hold it. Every
    satellite stands where ``elevation`` says, at 88°, 86° and 84° when it says nothing, and is
    visible unless ``visible`` says otherwise; ``linked`` are the satellites a ``Logical Link``
    joins it to.
    """
    heights = {**{S1: 88.0, S2: 86.0, S3: 84.0}, **(elevation or {})}
    sight = {**dict.fromkeys(heights, True), **(visible or {})}
    return SimViewSnapshot(
        sim_time_s=at_s,
        target_id=UE,
        active_neighbors=linked,
        extra={
            "roles": ["terminal"],
            "serving_satellite_node_id": serving,
            "satellite_rx_power_dbm": dict(power),
            "satellite_elevation_deg": heights,
            "satellite_visible": sight,
            "beam_handover_count": 0,
            "satellite_handover_count": 0,
            "node_enabled": True,
        },
    )


@dataclass
class Drive:
    """A hand-driven run of the policy: every batch it was given and every action it returned.

    The policy is given no blackboard and a source of random numbers that fails the test if drawn
    from: the policy has no use for either.
    """

    policy: Any
    params: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    actions: list[tuple[float, ControlAction]] = field(default_factory=list)

    def at(self, at_s: float, snapshot: SimViewSnapshot) -> list[ControlAction]:
        actions, states, _ = self.policy.on_tick_batch(
            at_s,
            {UE: snapshot},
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
    stream_id = "handover-satellite-test"

    def random(self) -> float:
        raise AssertionError("the policy has no use for a random number")

    def uniform(self, low: float, high: float) -> float:
        raise AssertionError("the policy has no use for a random number")

    def gauss(self, mu: float, sigma: float) -> float:
        raise AssertionError("the policy has no use for a random number")

    def integers(self, low: int, high: int) -> int:
        raise AssertionError("the policy has no use for a random number")

    def fork(self, sub_key: str) -> DeterministicRng:
        raise AssertionError("the policy has no use for a random number")


_EMPTY_BLACKBOARD: ReadOnlyBlackboard = _EmptyBlackboard()
_NEUTRAL_RNG: DeterministicRng = _NoDraws()


def handover_targets(actions: list[tuple[float, ControlAction]]) -> list[tuple[float, str]]:
    """``(when decided, which satellite)`` of every handover action."""
    return [(at_s, action.knob_writes[NEXT_HOP]["next_hop_node_id"]) for at_s, action in actions]


def policy() -> Any:
    return SatelliteHandoverPolicy()


# ---------------------------------------------------------------------------
# The declaration
# ---------------------------------------------------------------------------


def test_the_policy_is_declared_as_a_centralized_writer_of_routing_next_hop_in_its_own_stage() -> (
    None
):
    manifest = satellite_handover_manifest()
    ground_stage = handover_a3_manifest().stage

    assert manifest.plugin_id == "plugins_examples.handover_satellite"
    assert manifest.version == "1.0.0"
    assert manifest.kind is PluginKind.CONTROL_POLICY
    assert manifest.execution_mode is ControlExecutionMode.CENTRALIZED
    assert manifest.writes_knobs == (NEXT_HOP,)
    assert manifest.stage is not None and manifest.stage.stage_name == "satellite_handover"
    # Apart from the stage of the policy that hands a terminal between stations on the ground.
    assert ground_stage is not None and manifest.stage.stage_name != ground_stage.stage_name
    assert set(manifest.requires_observables) == {
        "serving_satellite_node_id",
        "satellite_rx_power_dbm",
        "satellite_elevation_deg",
        "satellite_visible",
    }
    assert manifest.entrypoint == "plugins_examples.handover_satellite:SatelliteHandoverPolicy"
    # The engine publishes what the policy reads and lets it write what it declares, and a
    # scenario may name the plugin through the platform's default registry.
    engine = reference_capability_manifest()
    assert set(manifest.requires_observables) <= set(engine.observables)
    assert set(manifest.writes_knobs) <= {knob.knob_id for knob in engine.knobs}
    assert official_manifests()[KEY] == manifest


def test_a_policy_instance_can_be_loaded_from_its_entrypoint() -> None:
    loaded = load_entrypoint("plugins_examples.handover_satellite:SatelliteHandoverPolicy")

    assert callable(loaded.on_tick_batch)
    assert callable(loaded.fallback_batch)
    assert loaded.fallback_batch(0.0, (UE,), "a worker was lost") == {}


# ---------------------------------------------------------------------------
# Received power, the hysteresis and the time to trigger
# ---------------------------------------------------------------------------


def test_a_candidate_within_the_hysteresis_of_the_serving_satellite_never_triggers_a_handover() -> (
    None
):
    drive = Drive(policy())

    for step in range(30):  # 6 s, far longer than the time to trigger
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0, S2: -45.0}))  # 2 dB stronger

    assert drive.actions == []


def test_a_handover_waits_for_the_time_to_trigger_and_not_less() -> None:
    """The candidate is received 5 dB stronger than the serving satellite from the first instant.
    The handover comes once that has held for the time to trigger, 1.0 s, and not before."""
    drive = Drive(policy(), {"min_time_of_stay_s": 0.0})

    for step in range(8):
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0, S2: -42.0}))

    assert handover_targets(drive.actions) == [(1.0, S2)]


def test_the_time_to_trigger_restarts_whenever_the_candidate_drops_back_within_the_hysteresis() -> (
    None
):
    drive = Drive(policy(), {"min_time_of_stay_s": 0.0})
    strong = {S1: -47.0, S2: -42.0}
    weak = {S1: -47.0, S2: -45.5}

    for step in range(12):  # holds 0.6 s, drops out for 0.6 s, then holds again from 1.2 s
        drive.at(0.2 * step, view(0.2 * step, power=strong if step not in (3, 4, 5) else weak))

    assert handover_targets(drive.actions) == [(2.2, S2)]


def test_a_handover_action_redirects_the_terminal_to_the_new_satellite() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    actions = drive.at(0.0, view(0.0, power={S1: -47.0, S2: -42.0}))

    (action,) = actions
    assert action.target_id == UE
    assert action.knob_writes == {
        NEXT_HOP: {
            "dst_node_id": "*",
            "next_hop_node_id": S2,
            "reason": action.knob_writes[NEXT_HOP]["reason"],
        }
    }
    assert S2 in action.reason and "5.0 dB" in action.reason


def test_a_handover_is_not_decided_again_while_the_engine_has_not_applied_it() -> None:
    """The first decision hands the terminal to sat-3, the strongest target. Until the engine has
    applied it the view still names sat-1 as serving, and no second handover is decided, though
    sat-3 then stops reaching the terminal and sat-2 would be chosen."""
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    drive.at(0.0, view(0.0, power={S1: -47.0, S2: -42.0, S3: -40.0}, linked=(S1, S2, S3)))
    for step in range(1, 6):
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0, S2: -42.0}))

    assert handover_targets(drive.actions) == [(0.0, S3)]


# ---------------------------------------------------------------------------
# The least time of stay
# ---------------------------------------------------------------------------


def test_the_least_time_of_stay_holds_the_terminal_with_the_satellite_it_has_joined() -> None:
    """sat-2 stands 5 dB above sat-1 from the start, but the terminal has only just come to sat-1:
    the first handover waits for the least time of stay, 3.0 s. The engine has applied it by 3.2 s,
    from when sat-1 stands 5 dB above sat-2 without interruption. The way back would be due at
    4.2 s; it waits until the terminal has been with sat-2 for 3.0 s."""
    drive = Drive(policy(), {"time_to_trigger_s": 1.0, "min_time_of_stay_s": 3.0})

    for step in range(35):
        at_s = 0.2 * step
        if at_s < 3.2:
            drive.at(at_s, view(at_s, serving=S1, power={S1: -47.0, S2: -42.0}))
        else:
            drive.at(at_s, view(at_s, serving=S2, power={S1: -42.0, S2: -47.0}))

    assert handover_targets(drive.actions) == [(3.0, S2), (6.2, S1)]


# ---------------------------------------------------------------------------
# What may be a target
# ---------------------------------------------------------------------------


def test_a_satellite_below_the_floor_on_elevation_is_never_a_target() -> None:
    """sat-2 is received 10 dB stronger than the serving satellite and stands at 8°, below the
    floor of 10°: at a low elevation the range is long and the signal is easily blocked, and the
    terminal is not handed to it."""
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    for step in range(4):
        drive.at(
            0.2 * step,
            view(0.2 * step, power={S1: -47.0, S2: -37.0}, elevation={S2: 8.0}),
        )

    assert drive.actions == []


def test_a_satellite_the_terminal_cannot_see_is_never_a_target() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    for step in range(4):
        drive.at(
            0.2 * step,
            view(0.2 * step, power={S1: -47.0, S2: -37.0}, visible={S2: False}),
        )

    assert drive.actions == []


def test_a_satellite_whose_beams_do_not_hold_the_terminal_is_never_a_target() -> None:
    """The terminal receives nothing from sat-2: it stands in none of its beams, and the satellite
    cannot serve it, however high it stands and however strong a signal it would send."""
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    for step in range(4):
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0}, elevation={S2: 89.0}))

    assert drive.actions == []


def test_a_satellite_the_terminal_has_no_logical_link_to_is_not_a_handover_target() -> None:
    """The next hop of a terminal's traffic must be a neighbour it can send to. sat-3 is the
    strongest satellite over the terminal, but no ``Logical Link`` joins them."""
    drive = Drive(policy(), {"time_to_trigger_s": 0.2, "min_time_of_stay_s": 0.0})
    seen = {S1: -47.0, S2: -40.0, S3: -30.0}

    for step in range(4):
        drive.at(0.2 * step, view(0.2 * step, power=seen, linked=(S1, S2)))

    assert handover_targets(drive.actions) == [(0.2, S2)]


def test_the_strongest_of_the_targets_is_chosen() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    found = drive.at(
        0.0,
        view(0.0, power={S1: -47.0, S2: -41.0, S3: -39.0}, linked=(S1, S2, S3)),
    )

    assert handover_targets([(0.0, found[0])]) == [(0.0, S3)]


def test_with_the_option_set_the_higher_satellite_is_chosen() -> None:
    """With ``prefer_higher_satellite`` the policy chooses, among the targets that stand above the
    serving satellite by the hysteresis, the one that stands highest: sat-3 at 89°, though sat-2 is
    received 2 dB stronger."""
    drive = Drive(
        policy(),
        {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0, "prefer_higher_satellite": True},
    )

    found = drive.at(
        0.0,
        view(
            0.0,
            power={S1: -47.0, S2: -41.0, S3: -43.0},
            elevation={S2: 80.0, S3: 89.0},
            linked=(S1, S2, S3),
        ),
    )

    assert handover_targets([(0.0, found[0])]) == [(0.0, S3)]


def test_with_the_option_set_a_satellite_lower_than_the_serving_one_is_never_a_target() -> None:
    """The option exists to keep a terminal from being handed down to a satellite that stands
    lower: sat-2 is received 8 dB stronger but stands at 80°, below the serving satellite's 88°."""
    drive = Drive(
        policy(),
        {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0, "prefer_higher_satellite": True},
    )

    for step in range(4):
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0, S2: -39.0}, elevation={S2: 80.0}))

    assert drive.actions == []


# ---------------------------------------------------------------------------
# A satellite that no longer reaches the terminal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["its beams have left the terminal", "it has set", "it is too low"])
def test_a_terminal_whose_satellite_no_longer_reaches_it_is_handed_over_at_once(how: str) -> None:
    """The satellite serving the terminal can no longer serve it, and another satellite can. The
    terminal is handed over at the next decision, without waiting for the hysteresis, the time to
    trigger or the time of stay: while it waited it would have no service from a satellite that
    could give it."""
    drive = Drive(policy(), {"time_to_trigger_s": 5.0, "min_time_of_stay_s": 5.0})
    both = {S1: -47.0, S2: -47.0}
    for step in range(3):  # sat-1 is no stronger than sat-2: nothing is decided
        drive.at(0.2 * step, view(0.2 * step, serving=S2, power=both))
    if how == "its beams have left the terminal":
        lost = view(0.6, serving=S2, power={S1: -47.0})
    elif how == "it has set":
        lost = view(0.6, serving=S2, power=both, visible={S2: False})
    else:
        lost = view(0.6, serving=S2, power=both, elevation={S2: 4.0})

    found = drive.at(0.6, lost)

    assert handover_targets(drive.actions) == [(0.6, S1)]
    assert found and "no longer" in found[0].reason


def test_a_terminal_whose_satellite_no_longer_reaches_it_and_that_has_no_target_stays() -> None:
    """No other satellite reaches the terminal: there is nothing to hand it over to, and its
    seconds without service are the measures' to count."""
    drive = Drive(policy())

    for step in range(4):
        drive.at(0.2 * step, view(0.2 * step, power={S1: -47.0} if step < 2 else {}))

    assert drive.actions == []


def test_a_terminal_that_is_served_by_no_satellite_is_left_alone() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    found = drive.at(0.0, view(0.0, serving=None, power={S2: -40.0}))

    assert found == []


# ---------------------------------------------------------------------------
# The rules of the control plane
# ---------------------------------------------------------------------------


def test_the_policy_keeps_its_memory_in_the_state_it_returns_and_nowhere_else() -> None:
    first, second = policy(), policy()
    snapshot = view(0.0, power={S1: -47.0, S2: -42.0})
    fresh = Drive(first, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    before = {name: getattr(first, name) for name in vars(first)}

    fresh.at(0.0, snapshot)
    # A second policy, and the first one given the state of a run that never happened, know
    # nothing about the first run.
    assert {name: getattr(first, name) for name in vars(first)} == before
    other = Drive(second, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    assert other.at(0.4, view(0.4, power={S1: -47.0, S2: -42.0})) == []
    # The same policy object, starting a run of its own, decides as it did the first time.
    again = Drive(first, {"time_to_trigger_s": 0.4, "min_time_of_stay_s": 0.0})
    assert again.at(0.0, snapshot) == []
    assert len(again.at(0.4, view(0.4, power={S1: -47.0, S2: -42.0}))) == 1


@pytest.mark.parametrize(
    "params",
    [
        {"hysteresis_db": float("nan")},
        {"time_to_trigger_s": -1.0},
        {"min_elevation_deg": 91.0},
        {"min_time_of_stay_s": "a while"},
        {"prefer_higher_satellite": "yes"},
    ],
)
def test_a_parameter_that_does_not_hold_is_refused(params: dict[str, Any]) -> None:
    drive = Drive(policy(), params)

    with pytest.raises(SchemaValidationError):
        drive.at(0.0, view(0.0, power={S1: -47.0, S2: -42.0}))


# ---------------------------------------------------------------------------
# Run for real on the reference engine
# ---------------------------------------------------------------------------

#: Where the two satellites of the crossing stand at the start, in phase along the park's meridian:
#: ``sat-1`` 0.7° past the park's zenith and moving away north, ``sat-2`` 0.5° short of it and
#: coming. The beams of a satellite cover about a hundred kilometres about the point beneath it,
#: so ``sat-1``'s sweep over the terminal and leave it within two seconds, while ``sat-2``'s
#: arrive and hold it for twenty more.
LEAD_PHASE_DEG = 30.7
NEXT_PHASE_DEG = 29.5
DECISION_MS = 100.0
#: A frame of the interfaces of the test: the longest a commit waits for its boundary.
FRAME_S = 0.011


def crossing_constellation() -> Constellation:
    """Two satellites at 550 km on the park's meridian, in two shells of one satellite each."""
    shells = [
        {
            "shell_id": shell_id,
            "altitude_km": 550.0,
            "inclination_deg": 90.0,
            "plane_count": 1,
            "satellites_per_plane": 1,
            "raan_offset_deg": 120.0,
            "phase_offset_deg": phase,
        }
        for shell_id, phase in (("lead", LEAD_PHASE_DEG), ("zenith", NEXT_PHASE_DEG))
    ]
    return Constellation.model_validate(
        {
            "constellation_id": "test-orbit",
            "version": "1.0.0",
            "name": "测试星座",
            "service_band": "S",
            "feeder_band": "Ka",
            "shells": shells,
        }
    )


def crossing_scenario(
    *, duration_s: float = 8.0, policy_bound: bool = True, params: dict[str, Any] | None = None
) -> ScenarioSpec:
    """One terminal at the park linked to two satellites over it, ``sat-1`` and ``sat-2`` in that
    order, so that ``sat-1`` serves it until a handover names ``sat-2``. No traffic. With
    ``policy_bound`` the satellite handover policy is bound over every node and polled every
    ``DECISION_MS``."""
    builder = ScenarioBuilder("crossing", duration_s=duration_s)
    builder.with_propagation("prop.free_space.v1")
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node("sat-1", shell_id="lead")
    builder.nodes["sat-2"] = satellite_node("sat-2", shell_id="zenith")
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="up-1", role=LinkRole.SERVICE)
    builder.with_link("ue", "rf0", "sat-2", "service", link_id="up-2", role=LinkRole.SERVICE)
    if policy_bound:
        builder.with_control_plugin(
            INSTANCE,
            MANIFEST,
            trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=DECISION_MS),
            params=dict(params or {}),
        )
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def registry(*manifests: PluginManifest) -> dict[tuple[str, str], PluginManifest]:
    return {(item.plugin_id, item.version): item for item in manifests}


def compiled(spec: ScenarioSpec, *manifests: PluginManifest) -> BuildPlan:
    sky = crossing_constellation()
    return compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=registry(MANIFEST, *manifests),
        constellations={(sky.constellation_id, sky.version): sky},
    )


def engine_for(spec: ScenarioSpec) -> ReferenceDiscreteEventAdapter:
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(compiled(spec), {}, spec.base_seed)
    return adapter


def run_with_policy(
    spec: ScenarioSpec,
) -> tuple[ReferenceDiscreteEventAdapter, list[Any]]:
    """Run ``spec`` on the reference engine under the control bridge, as the runner does: at every
    decision instant the bridge sees the engine's views, and each commit it returns is handed to
    the engine."""
    plan = compiled(spec)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    bridge = TickBatchedControlBridge(
        plan, registry(MANIFEST), plugins={KEY: SatelliteHandoverPolicy}
    )
    cursor = 0.0
    try:
        while (decision := bridge.next_decision_time(cursor, spec.duration_s)) is not None:
            adapter.step_until(decision)
            for commit in bridge.execute_decision_point(decision, adapter):
                adapter.apply_knob_commit(commit)
            cursor = decision
        adapter.step_until(spec.duration_s)
        return adapter, list(bridge.replay_entries())
    finally:
        bridge.close()


def ue_extra(adapter: ReferenceDiscreteEventAdapter) -> dict[str, Any]:
    return adapter.snapshot_views([UE])[UE].extra


def handover_events(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        event
        for event in adapter.collect_trace_events()
        if event.event_kind == "satellite_handover"
    ]


def test_a_scenario_binding_the_policy_compiles_and_gives_it_the_terminal_routing() -> None:
    plan = compiled(crossing_scenario())

    assert plan.scoped_knob_owners[f"{UE}::{NEXT_HOP}"] == INSTANCE
    assert "satellite_handover" in [slot.stage_name for slot in plan.control_dag]


def test_a_terminal_is_written_by_one_handover_policy_only() -> None:
    """The policy that hands a terminal between stations on the ground and the policy that hands
    it between satellites both write its next hop. A scenario that binds both over the terminal is
    refused before any run."""
    spec = crossing_scenario()
    a3 = handover_a3_binding(instance_id="handover")
    bound = spec.model_copy(
        update={"plugin_bindings": {**spec.plugin_bindings, a3.instance_id: a3}}
    )

    with pytest.raises(SingleWriterConflictError):
        compiled(bound, handover_a3_manifest())


def test_a_scenario_binding_the_policy_without_a_trigger_is_refused() -> None:
    """Every ``Control Policy Plugin`` states a low-frequency trigger: none means no declared rate,
    and the compiler refuses it, as it does for any policy."""
    spec = crossing_scenario()
    (binding,) = spec.plugin_bindings.values()
    untriggered = spec.model_copy(
        update={
            "plugin_bindings": {binding.instance_id: binding.model_copy(update={"trigger": None})}
        }
    )

    with pytest.raises(TriggerPolicyViolationError):
        compiled(untriggered)


def test_without_the_policy_a_terminal_stays_with_the_satellite_its_links_name_first() -> None:
    """With no policy bound, the terminal stays with ``sat-1`` after its beams have swept past it,
    although ``sat-2``'s hold it and both satellites stay in sight. From then on it has no service,
    and the run counts the rest of its seconds as seconds without."""
    spec = crossing_scenario(policy_bound=False)

    adapter = engine_for(spec)
    adapter.step_until(spec.duration_s)

    assert ue_extra(adapter)["serving_satellite_node_id"] == S1
    assert S1 not in ue_extra(adapter)["satellite_rx_power_dbm"]  # its beams have left the terminal
    assert S2 in ue_extra(adapter)["satellite_rx_power_dbm"]
    assert adapter.collect_results().terminal_service[0].satellite_handover_count == 0
    record = adapter.collect_results().terminal_service[0]
    assert 0.0 < record.served_s < 3.0  # until sat-1's beams left the terminal, about 1.4 s in
    assert record.no_service_s == pytest.approx(spec.duration_s - record.served_s, abs=1e-9)
    assert record.service_share == pytest.approx(record.served_s / spec.duration_s, abs=1e-9)


def test_a_terminal_is_handed_to_the_satellite_whose_beams_now_hold_it() -> None:
    """The beams of ``sat-1`` sweep over the terminal and leave it about two seconds in, while
    ``sat-2``'s arrive. The policy hands the terminal over at the first decision after ``sat-1`` no
    longer reaches it: that is one ``Satellite Handover``, counted and traced, apart from the
    changes of beam the terminal makes under ``sat-2`` afterwards."""
    step_s = DECISION_MS / 1000.0
    without = engine_for(crossing_scenario(policy_bound=False))
    left_at_s = None
    for step in range(1, 40):
        without.step_until(step * step_s)
        if S1 not in ue_extra(without)["satellite_rx_power_dbm"]:
            left_at_s = step * step_s
            break
    assert left_at_s is not None and 1.0 < left_at_s < 3.0  # about two seconds in, by the orbits

    spec = crossing_scenario()
    adapter, replay = run_with_policy(spec)

    (event,) = handover_events(adapter)
    assert event.target_id == UE
    assert event.payload["previous_satellite_node_id"] == S1
    assert event.payload["target_satellite_node_id"] == S2
    assert "no longer" in event.payload["reason"]
    # Not before the serving satellite stopped reaching the terminal, and within one decision
    # period and one frame after.
    assert left_at_s - 1e-9 <= event.sim_time_s <= left_at_s + step_s + FRAME_S
    record = adapter.collect_results().terminal_service[0]
    assert record.satellite_handover_count == 1
    assert record.beam_handover_count >= 1  # counted apart, under the new satellite
    # Before the handover sat-1's beams held the terminal and after it sat-2's do. In between —
    # from the moment sat-1's beams left the terminal until the handover took effect, within one
    # decision period and a frame — the terminal was served by a satellite that no longer reached
    # it, and the run counts that gap, to the sampling period, and nothing else, as seconds
    # without service.
    assert 0.0 <= record.no_service_s <= step_s + FRAME_S + REFRESH_S
    assert record.service_share == pytest.approx(1.0 - record.no_service_s / spec.duration_s)
    assert ue_extra(adapter)["serving_satellite_node_id"] == S2
    decided = [entry.actions for entry in replay if entry.actions]
    assert len(decided) == 1 and decided[0][0].target_id == UE
    # No station on the ground changed either: a Satellite Handover is not a Cell Handover between
    # stations.
    assert not [event for event in adapter.collect_trace_events() if event.event_kind == "handover"]


def test_the_least_time_of_stay_does_not_keep_a_terminal_with_a_satellite_that_is_lost() -> None:
    """The least time of stay guards against going back and forth between two satellites that both
    reach a terminal. It does not hold a terminal with a satellite that no longer reaches it."""
    adapter, _ = run_with_policy(crossing_scenario(params={"min_time_of_stay_s": 60.0}))

    (event,) = handover_events(adapter)
    assert event.sim_time_s < 3.0
    assert adapter.collect_results().terminal_service[0].satellite_handover_count == 1


def test_two_runs_with_one_seed_give_the_same_handover() -> None:
    def run() -> tuple[Any, list[Any]]:
        adapter, _ = run_with_policy(crossing_scenario())
        return adapter.collect_results(), list(adapter.collect_trace_events())

    first_results, first_events = run()
    again_results, again_events = run()

    assert again_results == first_results
    assert again_events == first_events
    assert first_results.terminal_service[0].satellite_handover_count == 1


# ---------------------------------------------------------------------------
# The platform's default catalogue of plugins
# ---------------------------------------------------------------------------

#: Marked expected to fail, strictly, until the coordinator registers the policy's implementation
#: in ``wsim/scheduler/official.py`` — a file outside the whitelist of the task that built the
#: policy. The strict mark turns the test red the moment that is done, so that the mark is then
#: removed and the test stands as the guard it is meant to be.
BLOCKED_ON_DEFAULT_CATALOGUE = pytest.mark.xfail(
    strict=True,
    reason="wsim/scheduler/official.py, the platform's default catalogue, is outside the whitelist"
    " of the task: it serves the policy's manifest and not yet its implementation",
)


@BLOCKED_ON_DEFAULT_CATALOGUE
def test_the_default_catalogue_serves_an_implementation_of_every_control_policy_it_declares() -> (
    None
):
    """``official_plugins()`` is the registry the command line, the gateway and an experiment serve
    by default. A scenario compiles against the manifests the registry serves and then runs the
    implementations it serves: a policy it declares and does not implement passes validation and
    stops its run with a typed refusal. Every control policy it declares to run in process has an
    implementation, the satellite handover policy among them."""
    catalog = official_plugins()

    declared = {
        key
        for key, manifest in catalog.manifests.items()
        if manifest.kind is PluginKind.CONTROL_POLICY
        and manifest.isolation is ExecutionIsolation.IN_PROCESS
    }
    assert declared
    assert declared <= set(catalog.control_plugins)
    assert catalog.control_plugins[KEY] is SatelliteHandoverPolicy


@BLOCKED_ON_DEFAULT_CATALOGUE
def test_a_scenario_binding_the_policy_runs_under_the_platforms_default_catalogue(
    tmp_path: Any,
) -> None:
    """The bridge that drives a run's policies is built by the platform from its default catalogue,
    as the command line, the gateway and an experiment build it. Under that bridge a scenario that
    binds the policy runs to its end, and its terminal is handed over: the run does not stop with
    the refusal raised for a policy declared but not implemented."""
    from test_engine_and_golden_phy.support import store_plan

    from wsim.scheduler import RunExecutor
    from wsim.store import SqliteArtifactStore

    spec = crossing_scenario()
    plan = compiled(spec)
    executor = RunExecutor(plugins=official_plugins())
    with SqliteArtifactStore(tmp_path / "authority") as store:
        executor.register_plugins(store)
        store_plan(plan, store)
        bridge = executor.control_hook(plan, store)
    assert bridge is not None
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    cursor = 0.0
    try:
        while (decision := bridge.next_decision_time(cursor, spec.duration_s)) is not None:
            adapter.step_until(decision)
            for commit in bridge.execute_decision_point(decision, adapter):
                adapter.apply_knob_commit(commit)
            cursor = decision
        adapter.step_until(spec.duration_s)
    finally:
        bridge.close()

    (event,) = handover_events(adapter)
    assert event.payload["target_satellite_node_id"] == S2
