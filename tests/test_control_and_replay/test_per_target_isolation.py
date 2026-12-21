"""``per_target`` at 64 nodes: one vectorized batch, isolated state, independent sub-RNG streams."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    ControlScope,
    SimViewSnapshot,
)
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.runtime import CENTRALIZED_STATE_KEY, TickBatchedControlBridge
from wsim.store import SqliteArtifactStore

from .support import compile_plan, control_manifest, events_of, pair_grid, registry, run, store_plan
from .test_bridge_in_process import TX_POWER, periodic

NODES = 64
INTERFACES = [f"iface:t{index:02d}:rf0" for index in range(NODES // 2)] + [
    f"iface:p{index:02d}:rf0" for index in range(NODES // 2)
]
TARGETS = frozenset(
    {"global", *(f"node:{item[len('iface:') :].split(':')[0]}" for item in INTERFACES), *INTERFACES}
)


@dataclass
class TallyPolicy:
    """A per-target policy: each target tallies its own ticks and draws from its own RNG.

    ``extra_draws`` makes the named targets burn extra random numbers after their first draw —
    a change confined to that target's own stream and action.
    """

    extra_draws: dict[str, int] = field(default_factory=dict)
    seen: list[tuple[float, str, float, int, float, float]] = field(default_factory=list)

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del params  # every target decides from its own view, state and RNG alone
        assert set(target_states) == set(target_views) == set(target_rngs)
        actions: dict[str, ControlAction] = {}
        states: dict[str, Any] = {}
        for target_id, rng in target_rngs.items():
            first = rng.random()
            for _ in range(self.extra_draws.get(target_id, 0)):
                rng.random()
            second = rng.uniform(0.0, 1.0)
            state = dict(target_states[target_id])
            state["ticks"] = state.get("ticks", 0) + 1
            state["draw_sum"] = state.get("draw_sum", 0.0) + second
            states[target_id] = state
            self.seen.append(
                (sim_time_s, target_id, first, state["ticks"], second, state["draw_sum"])
            )
            if target_id in INTERFACES:
                actions[target_id] = ControlAction(
                    target_id=target_id, knob_writes={TX_POWER: 15.0 + 5.0 * first}, reason="tally"
                )
        return actions, states, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        raise AssertionError("a healthy policy must never fall back")


def tally(store: SqliteArtifactStore, **policy_kwargs: Any) -> tuple[TallyPolicy, Any]:
    """Run the 64-node scenario under a per-target policy and return what the policy saw."""
    manifest = control_manifest(
        "power.agent",
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        execution_mode=ControlExecutionMode.PER_TARGET,
    )
    builder = pair_grid(NODES, duration_s=0.5).with_control(
        "agents", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    policy = TallyPolicy(**policy_kwargs)
    manifest_run = run(
        plan,
        store,
        hook=TickBatchedControlBridge(plan, registry(manifest), plugins={key(policy): policy}),
    )
    return policy, manifest_run


def key(policy: TallyPolicy) -> tuple[str, str]:
    return ("power.agent", "1.0.0")


def by_target(seen: list[tuple[float, str, float, int, float, float]]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {}
    for sim_time_s, target_id, *rest in seen:
        grouped.setdefault(target_id, []).append((sim_time_s, *rest))
    return grouped


def test_64_nodes_in_per_target_mode_are_one_batch_per_instant_not_64_calls(
    store: SqliteArtifactStore,
) -> None:
    policy, manifest_run = tally(store)

    instants = sorted({entry[0] for entry in policy.seen})
    assert instants == [0.0, 0.1, 0.2, 0.3, 0.4]
    targets = {entry[1] for entry in policy.seen}
    # The all_nodes scope is the closure of 64 nodes: global, the 64 nodes and their 64 Radio
    # Interfaces — 129 targets, each present exactly once per instant.
    assert len(targets) == 1 + NODES + NODES
    assert targets == TARGETS
    assert len(policy.seen) == len(instants) * len(targets)
    # One batched invocation per (sim_time_s, stage): the hook paused the engine five times.
    assert manifest_run.metrics_summary.control_decisions_count == len(instants)
    assert len(events_of(manifest_run, store, "knob_commit_scheduled")) == len(instants) * NODES


def test_each_target_keeps_its_own_state_across_ticks(store: SqliteArtifactStore) -> None:
    policy, _ = tally(store)

    grouped = by_target(policy.seen)
    for history in grouped.values():
        assert [entry[2] for entry in history] == [1, 2, 3, 4, 5]  # ticks
        running = 0.0
        for *_, second, draw_sum in history:
            running += second
            assert draw_sum == pytest.approx(running)
    # State never leaks between targets: a running sum is each target's own draws alone.
    sums = {target_id: history[-1][-1] for target_id, history in grouped.items()}
    assert len(set(sums.values())) == len(TARGETS)


def test_targets_draw_from_independent_deterministic_sub_rng_streams(
    store: SqliteArtifactStore,
) -> None:
    first_run, _ = tally(store)
    second_run, _ = tally(store)

    assert first_run.seen == second_run.seen  # same inputs, same draws: deterministic
    for instant in (0.0, 0.1, 0.2):
        draws = [entry[2] for entry in first_run.seen if entry[0] == instant]
        assert len(set(draws)) == len(TARGETS)  # 129 independent streams, never one shared draw


def test_changing_one_nodes_action_leaves_every_other_nodes_rng_draws_untouched(
    store: SqliteArtifactStore,
) -> None:
    baseline, baseline_manifest = tally(store)
    perturbed, perturbed_manifest = tally(store, extra_draws={"iface:t00:rf0": 7})

    base, other = by_target(baseline.seen), by_target(perturbed.seen)
    assert base["iface:t00:rf0"] != other["iface:t00:rf0"]  # the changed node ...
    assert [entry[2] for entry in base["iface:t00:rf0"]] == [
        entry[2] for entry in other["iface:t00:rf0"]
    ]
    for target_id in TARGETS - {"iface:t00:rf0"}:
        assert other[target_id] == base[target_id]  # ... and nothing else moved
    assert (
        perturbed_manifest.metrics_summary.total_hop_transmissions
        == baseline_manifest.metrics_summary.total_hop_transmissions
    )


def test_per_target_mode_hands_a_plugin_a_state_and_an_rng_per_target(
    store: SqliteArtifactStore,
) -> None:
    policy, _ = tally(store)

    grouped = by_target(policy.seen)
    assert set(grouped) == TARGETS
    assert CENTRALIZED_STATE_KEY not in grouped


def test_the_same_policy_in_centralized_mode_sees_one_key_for_the_whole_scope(
    store: SqliteArtifactStore,
) -> None:
    from dataclasses import dataclass as dc

    @dc
    class KeysOnly(TallyPolicy):
        def on_tick_batch(
            self,
            sim_time_s: float,
            target_views: dict[str, SimViewSnapshot],
            target_states: dict[str, Any],
            blackboard_in: ReadOnlyBlackboard,
            target_rngs: dict[str, DeterministicRng],
            params: dict[str, Any],
        ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
            del sim_time_s, blackboard_in, params
            self.seen.append(
                (
                    0.0,
                    ",".join(sorted(target_states)),
                    0.0,
                    len(target_rngs),
                    0.0,
                    len(target_views),
                )
            )
            return {}, {}, {}

    manifest = control_manifest(
        "power.agent", stage="spectrum_control", execution_mode=ControlExecutionMode.CENTRALIZED
    )
    builder = pair_grid(NODES, duration_s=0.2).with_control(
        "agents", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    policy = KeysOnly()
    run(
        plan,
        store,
        hook=TickBatchedControlBridge(plan, registry(manifest), plugins={key(policy): policy}),
    )

    assert [(entry[1], entry[3], entry[5]) for entry in policy.seen] == [
        (CENTRALIZED_STATE_KEY, 1, 129)
    ] * 2
