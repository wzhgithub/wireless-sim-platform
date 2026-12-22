"""Trigger kinds on the decision calendar: frame grids and ``windowed_event`` cooldowns."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from wsim.contracts import (
    BuildPlan,
    ControlScope,
    PluginManifest,
    SemanticValidationError,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.models import SimViewSnapshot
from wsim.runtime import ControlCalendar, TickBatchedControlBridge
from wsim.store import SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    compile_plan,
    control_manifest,
    jammed_link,
    plain_link,
    quiet_link,
    read_control_log,
    registry,
    run,
    store_plan,
)
from .test_bridge_in_process import RecordingPolicy

WINDOWED = TriggerKind.WINDOWED_EVENT
REACT = "react.policy"
A_RF0 = "iface:a:rf0"


def driven(
    store: SqliteArtifactStore,
    plan: BuildPlan,
    manifests: Mapping[tuple[str, str], PluginManifest],
    policy: RecordingPolicy | None = None,
    **bridge_kwargs: Any,
) -> tuple[TickBatchedControlBridge, Any, RecordingPolicy]:
    """Run ``plan`` under a bridge whose plugins are recording, and hand back what was observed."""
    shared = policy if policy is not None else RecordingPolicy()
    bridge = TickBatchedControlBridge(
        plan, manifests, plugins={key: shared for key in manifests}, **bridge_kwargs
    )
    manifest = run(plan, store, hook=bridge)
    return bridge, manifest, shared


def instants_of(
    store: SqliteArtifactStore, builder: ScenarioBuilder, *manifests: PluginManifest
) -> list[float]:
    manifests_by_key = registry(*manifests)
    plan = store_plan(compile_plan(builder.build(), manifests_by_key), store)
    bridge, _, _ = driven(store, plan, manifests_by_key)
    return list(bridge.decision_times)


# --------------------------------------------------------------------------
# frame_boundary
# --------------------------------------------------------------------------


def test_a_frame_boundary_trigger_fires_on_every_control_frame(store: SqliteArtifactStore) -> None:
    """Without ``interval_ms`` a frame trigger uses the reference engine's 10 ms control frame."""
    manifest = control_manifest("frame.policy", stage="routing")
    builder = quiet_link(duration_s=0.05).with_control(
        "frames", manifest, trigger=TriggerPolicy(kind=TriggerKind.FRAME_BOUNDARY)
    )

    assert instants_of(store, builder, manifest) == [0.0, 0.01, 0.02, 0.03, 0.04]


def test_a_frame_boundary_trigger_honours_its_declared_frame(store: SqliteArtifactStore) -> None:
    manifest = control_manifest("frame.policy", stage="routing")
    builder = quiet_link(duration_s=0.2).with_control(
        "frames",
        manifest,
        trigger=TriggerPolicy(kind=TriggerKind.FRAME_BOUNDARY, interval_ms=50.0),
    )

    assert instants_of(store, builder, manifest) == [0.0, 0.05, 0.1, 0.15]


def test_the_end_of_a_scenario_is_never_a_decision_instant(store: SqliteArtifactStore) -> None:
    """A decision at ``duration_s`` could never take effect, so no trigger fires there."""
    manifest = control_manifest("periodic.policy", stage="routing")
    builder = quiet_link(duration_s=0.3).with_control(
        "every-100ms",
        manifest,
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
    )

    assert instants_of(store, builder, manifest) == [0.0, 0.1, 0.2]


def test_an_instant_is_the_union_of_every_trigger_grid_of_the_plan(
    store: SqliteArtifactStore,
) -> None:
    fast = control_manifest("fast.policy", stage="sensing")
    slow = control_manifest("slow.policy", stage="spectrum_control")
    builder = quiet_link(duration_s=0.35)
    builder.with_control(
        "fast", fast, trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0)
    )
    builder.with_control(
        "slow", slow, trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=150.0)
    )

    assert instants_of(store, builder, fast, slow) == [0.0, 0.1, 0.15, 0.2, 0.3]


def test_only_the_instances_on_the_grid_run_at_a_shared_instant(store: SqliteArtifactStore) -> None:
    fast = control_manifest("fast.policy", stage="sensing")
    slow = control_manifest("slow.policy", stage="spectrum_control")
    builder = quiet_link(duration_s=0.35)
    builder.with_control(
        "fast", fast, trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0)
    )
    builder.with_control(
        "slow", slow, trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=150.0)
    )
    fast_policy, slow_policy = RecordingPolicy(), RecordingPolicy()
    manifests = registry(fast, slow)
    plan = store_plan(compile_plan(builder.build(), manifests), store)
    bridge = TickBatchedControlBridge(
        plan,
        manifests,
        plugins={("fast.policy", "1.0.0"): fast_policy, ("slow.policy", "1.0.0"): slow_policy},
    )

    run(plan, store, hook=bridge)

    assert [batch.sim_time_s for batch in fast_policy.calls] == [0.0, 0.1, 0.2, 0.3]
    assert [batch.sim_time_s for batch in slow_policy.calls] == [0.0, 0.15, 0.3]
    assert manifest_of(bridge, store).metrics_summary.control_decisions_count == 5


def manifest_of(bridge: TickBatchedControlBridge, store: SqliteArtifactStore) -> Any:
    return store.list_runs()[-1]


# --------------------------------------------------------------------------
# windowed_event: polled on a window grid, bounded by min_cooldown_ms
# --------------------------------------------------------------------------


def windowed(*, cooldown_ms: float, window_ms: float | None = None) -> TriggerPolicy:
    return TriggerPolicy(
        kind=WINDOWED,
        event_kind="jamming_detected",
        interval_ms=window_ms,
        min_cooldown_ms=cooldown_ms,
    )


def test_a_windowed_event_never_fires_faster_than_its_cooldown(store: SqliteArtifactStore) -> None:
    """The jammer is on for the whole run, so the event holds at every poll from the first jammed
    reception on — and the instance still runs only once per ``min_cooldown_ms``."""
    manifest = control_manifest(REACT, stage="spectrum_control")
    builder = jammed_link(duration_s=0.8).with_control(
        "react", manifest, scope=ControlScope(node_ids=("b",)), trigger=windowed(cooldown_ms=250.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    bridge, run_manifest, policy = driven(store, plan, registry(manifest))

    assert [batch.sim_time_s for batch in policy.calls] == [0.25, 0.5, 0.75]
    gaps = [
        later - earlier for earlier, later in zip([0.0, 0.25, 0.5], [0.25, 0.5, 0.75], strict=True)
    ]
    assert min(gaps) >= 0.25 - 1e-9
    # With no window of its own the event is polled once per cooldown; nothing fires at t = 0,
    # before any reception has been adjudicated.
    assert list(bridge.decision_times) == [0.0, 0.25, 0.5, 0.75]
    assert len(read_control_log(run_manifest, store)) == 3
    assert run_manifest.metrics_summary.control_decisions_count == 4


def test_a_windowed_event_polled_often_still_waits_out_its_cooldown(
    store: SqliteArtifactStore,
) -> None:
    """A 50 ms window polls sixteen times more often than the cooldown allows the plugin to run."""
    manifest = control_manifest(REACT, stage="spectrum_control")
    builder = jammed_link(duration_s=0.8).with_control(
        "react",
        manifest,
        scope=ControlScope(node_ids=("b",)),
        trigger=windowed(cooldown_ms=250.0, window_ms=50.0),
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    bridge, _, policy = driven(store, plan, registry(manifest))

    # The first packet goes on the air at t = 0 and is adjudicated jammed 2.4 ms later, so the
    # event holds at every poll from 0.05 s on; the cooldown still spaces the runs by 250 ms.
    assert [batch.sim_time_s for batch in policy.calls] == [0.05, 0.3, 0.55]
    # During a cooldown the engine is not even paused for this instance: the decision instants
    # jump straight from one firing to the earliest instant the next one is allowed.
    assert list(bridge.decision_times) == [0.0, 0.05, 0.3, 0.55]


# --------------------------------------------------------------------------
# the built-in "jamming_decision" event: the red force's periodic window
# --------------------------------------------------------------------------


def jam_decision(*, cooldown_ms: float) -> TriggerPolicy:
    return TriggerPolicy(kind=WINDOWED, event_kind="jamming_decision", min_cooldown_ms=cooldown_ms)


def test_the_jamming_decision_event_holds_whenever_the_instance_has_targets(
    store: SqliteArtifactStore,
) -> None:
    """A jamming decision is called for in every window of the instance: whether anything
    changes is the policy's own decision, made from the Control Blackboard, which the detector
    cannot see. So the event holds wherever the instance has target views — even here, where
    nothing is jammed and no victim ever transmits — and ``min_cooldown_ms`` bounds how often
    the policy runs."""
    manifest = control_manifest(REACT, stage="spectrum_control")
    builder = plain_link(duration_s=0.6).with_control(
        "react",
        manifest,
        scope=ControlScope(node_ids=("b",)),
        trigger=jam_decision(cooldown_ms=250.0),
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    bridge, _, policy = driven(store, plan, registry(manifest))

    assert [batch.sim_time_s for batch in policy.calls] == [0.0, 0.25, 0.5]
    assert list(bridge.decision_times) == [0.0, 0.25, 0.5]


def test_the_jamming_decision_event_is_built_in_and_evaluated_by_the_bridge(
    store: SqliteArtifactStore,
) -> None:
    """The bridge knows the event without a registered detector, like the threshold events."""
    from wsim.runtime.control_bridge import WINDOWED_EVENTS

    assert "jamming_decision" in WINDOWED_EVENTS


def test_a_windowed_event_that_never_holds_never_runs_the_plugin(
    store: SqliteArtifactStore,
) -> None:
    manifest = control_manifest(REACT, stage="spectrum_control")
    builder = plain_link(duration_s=0.2).with_control(
        "react", manifest, scope=ControlScope(node_ids=("b",)), trigger=windowed(cooldown_ms=50.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    bridge, run_manifest, policy = driven(store, plan, registry(manifest))

    assert policy.calls == []
    assert list(bridge.decision_times) == [0.0, 0.05, 0.1, 0.15]
    assert run_manifest.control_replay_log_uri is None
    assert run_manifest.metrics_summary.control_decisions_count == 4


def test_a_custom_windowed_event_can_be_registered_with_the_bridge(
    store: SqliteArtifactStore,
) -> None:
    """A platform user may name an event the bridge does not know and supply its detector."""
    manifest = control_manifest("custom.event", stage="routing")
    builder = plain_link(duration_s=0.2).with_control(
        "custom",
        manifest,
        scope=ControlScope(node_ids=("a",)),
        trigger=TriggerPolicy(kind=WINDOWED, event_kind="uplink_busy", min_cooldown_ms=50.0),
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    def uplink_busy(views: Mapping[str, SimViewSnapshot], params: Mapping[str, Any]) -> bool:
        del params  # this event is defined by state alone: a Radio Interface is on the air
        return any(view.interface_state.get("transmitting") for view in views.values())

    bridge, _, policy = driven(
        store, plan, registry(manifest), event_detectors={"uplink_busy": uplink_busy}
    )

    # The flow offers one packet every 100 ms; the only window boundary at which `a` is then on
    # the air (and the engine has already settled that instant) is t = 0.1.
    assert [batch.sim_time_s for batch in policy.calls] == [0.1]
    assert all(batch.targets == (A_RF0, "node:a") for batch in policy.calls)


def test_a_windowed_event_the_bridge_cannot_evaluate_is_refused_before_the_run(
    store: SqliteArtifactStore,
) -> None:
    manifest = control_manifest("custom.event", stage="routing")
    builder = plain_link(duration_s=0.2).with_control(
        "custom",
        manifest,
        trigger=TriggerPolicy(kind=WINDOWED, event_kind="something_happened", min_cooldown_ms=50.0),
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    with pytest.raises(SemanticValidationError, match="something_happened"):
        TickBatchedControlBridge(
            plan, registry(manifest), plugins={("custom.event", "1.0.0"): RecordingPolicy()}
        )


# --------------------------------------------------------------------------
# The calendar on its own
# --------------------------------------------------------------------------


def grid(duration_s: float, **triggers: TriggerPolicy) -> ControlCalendar:
    return ControlCalendar(triggers, duration_s=duration_s)


def walk(calendar: ControlCalendar) -> list[float]:
    instants: list[float] = []
    cursor, started = 0.0, False
    while (instant := calendar.next_instant(cursor, started=started)) is not None:
        instants.append(instant)
        cursor, started = instant, True
    return instants


def test_the_calendar_starts_at_zero_and_walks_every_grid_point_inside_the_scenario() -> None:
    calendar = grid(0.35, every_100ms=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0))

    assert walk(calendar) == [0.0, 0.1, 0.2, 0.3]


def test_an_empty_calendar_has_no_instant() -> None:
    assert grid(1.0).next_instant(0.0, started=False) is None


def test_the_calendar_skips_a_windowed_instance_until_its_cooldown_has_passed() -> None:
    trigger = TriggerPolicy(kind=WINDOWED, event_kind="jamming_detected", min_cooldown_ms=250.0)
    calendar = grid(1.0, react=trigger)

    assert calendar.next_instant(0.0, started=False) == 0.0
    assert calendar.due(0.0) == {"react"}
    calendar.mark_fired("react", 0.0)
    # Not polled again before 0.25 s, and 0.25 s itself is allowed: that is exactly the cooldown.
    assert calendar.next_instant(0.0, started=True) == 0.25
    assert calendar.next_instant(0.1, started=True) == 0.25
    assert calendar.due(0.25) == {"react"}


def test_a_cooldown_that_is_not_a_multiple_of_the_window_rounds_up_to_the_next_window() -> None:
    trigger = TriggerPolicy(
        kind=WINDOWED, event_kind="jamming_detected", interval_ms=100.0, min_cooldown_ms=250.0
    )
    calendar = grid(1.0, react=trigger)
    calendar.mark_fired("react", 0.1)

    assert calendar.next_instant(0.1, started=True) == 0.4  # 0.35 is not on the 100 ms grid
    assert calendar.due(0.4) == {"react"}
