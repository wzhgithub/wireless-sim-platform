"""``TickBatchedControlBridge`` in ``in_process`` isolation (Seam S2): batching, ``Δt``, guards."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    ControlReplayEntry,
    ControlScope,
    FailureReasonCode,
    PluginManifest,
    RunnerState,
    SchemaValidationError,
    SingleWriterConflictError,
    StagePlacement,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.errors import WsimError
from wsim.contracts.models import SimViewSnapshot
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.runtime import FallbackKind, SimulationRunner, TickBatchedControlBridge
from wsim.store import SqliteArtifactStore

from .support import (
    CommitSpy,
    compile_plan,
    control_manifest,
    events_of,
    plain_link,
    read_control_log,
    registry,
    run,
    store_plan,
)

A_RF0 = "iface:a:rf0"
B_RF0 = "iface:b:rf0"
TX_POWER = "radio.tx_power_dbm"
MCS = "radio.mcs"
TOPIC = "spectrum_occupancy"


@dataclass
class Batch:
    """One ``on_tick_batch`` invocation as the plugin saw it."""

    sim_time_s: float
    targets: tuple[str, ...]
    states: dict[str, Any]
    blackboard: dict[str, Any]
    rng_draws: dict[str, float]
    rng_ids: dict[str, str]
    params: dict[str, Any]


Answer = Callable[[Batch], tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]]


def hold(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
    return {}, {}, {}


@dataclass
class RecordingPolicy:
    """A ``ControlPolicyPlugin`` that records every batch and answers through ``answer``."""

    answer: Answer = hold
    fallback_power_dbm: float | None = 10.0
    calls: list[Batch] = field(default_factory=list)
    fallback_calls: list[tuple[float, tuple[str, ...], str]] = field(default_factory=list)

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        draws = {key: rng.random() for key, rng in target_rngs.items()}
        batch = Batch(
            sim_time_s=sim_time_s,
            targets=tuple(target_views),
            states={
                key: dict(value) if isinstance(value, dict) else value
                for key, value in target_states.items()
            },
            blackboard=blackboard_in.snapshot(),
            rng_draws=draws,
            rng_ids={key: rng.stream_id for key, rng in target_rngs.items()},
            params=dict(params),
        )
        self.calls.append(batch)
        return self.answer(batch)

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        self.fallback_calls.append((sim_time_s, target_ids, reason))
        if self.fallback_power_dbm is None:
            return {}
        return {
            target_id: ControlAction(
                target_id=target_id,
                knob_writes={TX_POWER: self.fallback_power_dbm},
                reason="safe hold",
            )
            for target_id in target_ids
            if target_id.startswith("iface:")
        }


def power_answer(power_dbm: float, reason: str = "boost") -> Answer:
    def answer(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        actions = {
            target_id: ControlAction(
                target_id=target_id, knob_writes={TX_POWER: power_dbm}, reason=reason
            )
            for target_id in batch.targets
            if target_id.startswith("iface:")
        }
        return actions, {}, {}

    return answer


def periodic(ms: float) -> TriggerPolicy:
    return TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=ms)


def tx_power_manifest(
    *,
    decision_delay_s: float = 0.0,
    execution_mode: ControlExecutionMode = ControlExecutionMode.CENTRALIZED,
) -> PluginManifest:
    return control_manifest(
        "power.step",
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        decision_delay_s=decision_delay_s,
        execution_mode=execution_mode,
    )


def test_a_periodic_policy_runs_once_per_decision_point_and_commits_after_its_delay(
    store: SqliteArtifactStore,
) -> None:
    """One ``on_tick_batch`` per decision point; each knob write is a ``Δt``-delayed commit."""
    manifest = tx_power_manifest(decision_delay_s=0.02)
    builder = plain_link().with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",)), trigger=periodic(200.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    policy = RecordingPolicy(answer=power_answer(26.0))

    bridge = TickBatchedControlBridge(
        plan, registry(manifest), plugins={("power.step", "1.0.0"): policy}
    )
    manifest_run = run(plan, store, hook=bridge)

    # The trigger grid: every 200 ms strictly inside the 1.0 s scenario, the first at t = 0.
    assert [batch.sim_time_s for batch in policy.calls] == [0.0, 0.2, 0.4, 0.6, 0.8]
    for batch in policy.calls:
        assert batch.targets == (A_RF0, "node:a")  # the node scope expanded to its closure
        assert batch.params == {}
    # Every commit was scheduled at the decision time plus Δt ...
    scheduled = events_of(manifest_run, store, "knob_commit_scheduled")
    assert [(event.sim_time_s, event.payload["apply_at_s"]) for event in scheduled] == [
        (0.0, 0.02),
        (0.2, 0.22),
        (0.4, 0.42),
        (0.6, 0.62),
        (0.8, 0.82),
    ]
    assert {event.payload["apply_boundary"] for event in scheduled} == {"next_tx_boundary"}
    assert {tuple(event.payload["dirty_graphs"]) for event in scheduled} == {
        ("interference_graph",)
    }
    assert {event.payload["source_instance_id"] for event in scheduled} == {"power"}
    # ... and applied at the first instant the Radio Interface was idle, never before.
    applied = events_of(manifest_run, store, "knob_commit_applied")
    assert len(applied) == 5
    for event, decision_s in zip(applied, [0.0, 0.2, 0.4, 0.6, 0.8], strict=True):
        assert event.payload["apply_at_s"] == pytest.approx(decision_s + 0.02)
        assert event.sim_time_s >= decision_s + 0.02 - 1e-9
        assert event.payload["value"] == 26.0
    assert manifest_run.metrics_summary.control_decisions_count == 5
    assert manifest_run.metrics_summary.control_fallback_count == 0
    log = read_log(manifest_run, store)
    assert [(entry.sim_time_s, entry.stage_name, entry.instance_id) for entry in log] == [
        (0.0, "spectrum_control", "power"),
        (0.2, "spectrum_control", "power"),
        (0.4, "spectrum_control", "power"),
        (0.6, "spectrum_control", "power"),
        (0.8, "spectrum_control", "power"),
    ]
    assert all(entry.fallback_triggered is False for entry in log)
    assert all(entry.target_ids == (A_RF0, "node:a") for entry in log)


def read_log(manifest_run: Any, store: SqliteArtifactStore) -> tuple[ControlReplayEntry, ...]:
    return read_control_log(manifest_run, store)


def test_centralized_mode_hands_the_plugin_one_state_and_one_rng_and_keeps_it_across_ticks(
    store: SqliteArtifactStore,
) -> None:
    manifest = tx_power_manifest()
    builder = plain_link(duration_s=0.5).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )

    def answer(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        state = dict(next(iter(batch.states.values())))
        state["ticks"] = state.get("ticks", 0) + 1
        key = next(iter(batch.states))
        return {}, {key: state}, {}

    policy = RecordingPolicy(answer=answer)
    bridge = TickBatchedControlBridge(
        plan := store_plan(compile_plan(builder.build(), registry(manifest)), store),
        registry(manifest),
        plugins={("power.step", "1.0.0"): policy},
    )
    run(plan, store, hook=bridge)

    assert [batch.states for batch in policy.calls] == [
        {"central": {}},
        {"central": {"ticks": 1}},
        {"central": {"ticks": 2}},
        {"central": {"ticks": 3}},
        {"central": {"ticks": 4}},
    ]
    for batch in policy.calls:
        # One binding RNG for the whole scope, and a fresh sub-stream at every batch.
        assert list(batch.rng_ids) == ["central"]
        assert batch.rng_ids["central"] == "control/power/central"
    assert len({batch.rng_draws["central"] for batch in policy.calls}) == 5
    assert [batch.targets for batch in policy.calls][0] == (
        "global",
        "iface:a:rf0",
        "iface:b:rf0",
        "node:a",
        "node:b",
    )


def test_a_state_a_plugin_returns_for_a_target_outside_its_batch_is_rejected(
    store: SqliteArtifactStore,
) -> None:
    manifest = tx_power_manifest(execution_mode=ControlExecutionMode.PER_TARGET)
    builder = plain_link(duration_s=0.2).with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",)), trigger=periodic(100.0)
    )

    def answer(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        return {}, {"iface:nobody:rf0": {}}, {}

    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    bridge = TickBatchedControlBridge(
        plan, registry(manifest), plugins={("power.step", "1.0.0"): RecordingPolicy(answer=answer)}
    )

    with pytest.raises(SchemaValidationError, match="outside"):
        run(plan, store, hook=bridge)


def test_a_plugin_that_writes_a_knob_it_does_not_own_fails_the_run_before_any_commit(
    store: SqliteArtifactStore,
) -> None:
    """GC-4c: the runtime re-checks the plan's single-writer ownership on every write."""
    power = control_manifest("power.alpha", stage="spectrum_control", writes_knobs=(TX_POWER,))
    mcs = control_manifest("mcs.alpha", stage="spectrum_control", writes_knobs=(MCS,))
    builder = plain_link(duration_s=0.3)
    builder.with_control("power-a", power, scope=ControlScope(node_ids=("a",)))
    builder.with_control("mcs-b", mcs, scope=ControlScope(node_ids=("b",)))
    plan = store_plan(compile_plan(builder.build(), registry(power, mcs)), store)

    def rogue(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        # The MCS policy owns radio.mcs on b only; here it writes a's power and b's power.
        return (
            {
                A_RF0: ControlAction(target_id=A_RF0, knob_writes={TX_POWER: 30.0}),
                B_RF0: ControlAction(target_id=B_RF0, knob_writes={TX_POWER: 30.0}),
            },
            {},
            {},
        )

    bridge = TickBatchedControlBridge(
        plan,
        registry(power, mcs),
        plugins={
            ("power.alpha", "1.0.0"): RecordingPolicy(),
            ("mcs.alpha", "1.0.0"): RecordingPolicy(answer=rogue),
        },
    )
    engine = CommitSpy()
    runner = SimulationRunner()

    with pytest.raises(SingleWriterConflictError) as exc_info:
        runner(plan, engine, store, control_hook=bridge)

    error: WsimError = exc_info.value
    assert error.http_status == 422
    assert error.error_code == "SINGLE_WRITER_CONFLICT"
    assert error.details == {
        "owner": "power-a",
        "claimant": "mcs-b",
        "knob_id": TX_POWER,
        "target_id": A_RF0,
    }
    assert runner.history[-1] is RunnerState.RUN_FAILED
    assert runner.error is error
    # The whole decision point is checked before anything reaches the engine.
    assert engine.commits == []


def test_a_plugin_that_writes_a_blackboard_topic_it_does_not_own_fails_the_run(
    store: SqliteArtifactStore,
) -> None:
    sensing = control_manifest("sensing.a", stage="sensing", writes_topics=(TOPIC,))
    other = control_manifest("sensing.b", stage="sensing", writes_topics=("other_topic",))
    builder = plain_link(duration_s=0.2)
    builder.with_control("sense-a", sensing, scope=ControlScope(node_ids=("a",)))
    builder.with_control("sense-b", other, scope=ControlScope(node_ids=("b",)))
    plan = store_plan(compile_plan(builder.build(), registry(sensing, other)), store)

    def rogue(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        return {}, {}, {B_RF0: {"other_topic": {"jammed": True}}}

    bridge = TickBatchedControlBridge(
        plan,
        registry(sensing, other),
        plugins={
            ("sensing.a", "1.0.0"): RecordingPolicy(answer=rogue),
            ("sensing.b", "1.0.0"): RecordingPolicy(),
        },
    )

    with pytest.raises(SingleWriterConflictError) as exc_info:
        run(plan, store, hook=bridge)
    assert exc_info.value.details["topic"] == "other_topic"
    assert exc_info.value.details["owner"] == "sense-b"
    assert exc_info.value.details["claimant"] == "sense-a"


# --------------------------------------------------------------------------
# Timeout and crash fallback (GC-4b, in_process)
# --------------------------------------------------------------------------


def slow_answer(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
    # Deliberately far slower than the plugin's timeout budget; only this double reads a clock.
    time.sleep(0.4)
    return {}, {}, {}


def crashing_answer(
    batch: Batch,
) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
    raise RuntimeError("policy weights went missing")


@pytest.mark.parametrize(
    ("answer", "kind"),
    [(slow_answer, "timeout"), (crashing_answer, "plugin_error")],
    ids=["timeout", "exception"],
)
def test_a_plugin_that_times_out_or_raises_is_replaced_by_its_fallback_and_the_run_completes(
    store: SqliteArtifactStore, answer: Answer, kind: str
) -> None:
    manifest = control_manifest(
        "power.step", stage="spectrum_control", writes_knobs=(TX_POWER,), timeout_ms=60
    )
    builder = plain_link(duration_s=0.2).with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",)), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    policy = RecordingPolicy(answer=answer, fallback_power_dbm=10.0)
    bridge = TickBatchedControlBridge(
        plan, registry(manifest), plugins={("power.step", "1.0.0"): policy}
    )

    manifest_run = run(plan, store, hook=bridge)  # returns: nothing deadlocks

    assert manifest_run.runner_state is RunnerState.SUCCEEDED
    assert manifest_run.metrics_summary.control_decisions_count == 2
    assert manifest_run.metrics_summary.control_fallback_count == 2
    assert FailureReasonCode.CONTROL_TIMEOUT_FALLBACK not in {
        FailureReasonCode(reason) for reason in manifest_run.metrics_summary.failure_reason_counts
    }  # a control fallback is never filed as a packet failure
    # The plugin's own fallback was consulted, with the frozen reason, for the whole batch ...
    assert policy.fallback_calls == [
        (0.0, (A_RF0, "node:a"), FailureReasonCode.CONTROL_TIMEOUT_FALLBACK.value),
        (0.1, (A_RF0, "node:a"), FailureReasonCode.CONTROL_TIMEOUT_FALLBACK.value),
    ]
    # ... its action took effect ...
    applied = events_of(manifest_run, store, "knob_commit_applied")
    # Dated at the decision (Δt = 0), applied no earlier, at the knob's own boundary.
    assert [(event.payload["apply_at_s"], event.payload["value"]) for event in applied] == [
        (0.0, 10.0),
        (0.1, 10.0),
    ]
    assert all(event.sim_time_s >= event.payload["apply_at_s"] for event in applied)
    # ... and the log records the fallback cleanly on every entry.
    log = read_log(manifest_run, store)
    assert [(entry.fallback_triggered, entry.fallback_reason) for entry in log] == [
        (True, "CONTROL_TIMEOUT_FALLBACK"),
        (True, "CONTROL_TIMEOUT_FALLBACK"),
    ]
    assert all(len(entry.actions) == 1 and entry.actions[0].reason == "safe hold" for entry in log)
    assert [(item.kind, item.held, item.instance_id) for item in bridge.fallbacks] == [
        (FallbackKind(kind), False, "power"),
        (FallbackKind(kind), False, "power"),
    ]


def test_the_platform_holds_the_knobs_when_no_fallback_is_reachable(
    store: SqliteArtifactStore,
) -> None:
    """A plugin whose fallback fails too leaves every knob where it was — and the run goes on."""
    manifest = control_manifest(
        "power.step", stage="spectrum_control", writes_knobs=(TX_POWER,), timeout_ms=60
    )
    builder = plain_link(duration_s=0.1).with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",)), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    class DeadFallback(RecordingPolicy):
        def fallback_batch(
            self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
        ) -> dict[str, ControlAction]:
            raise RuntimeError("fallback unavailable")

    bridge = TickBatchedControlBridge(
        plan,
        registry(manifest),
        plugins={("power.step", "1.0.0"): DeadFallback(answer=crashing_answer)},
    )

    manifest_run = run(plan, store, hook=bridge)

    assert manifest_run.metrics_summary.control_fallback_count == 1
    assert events_of(manifest_run, store, "knob_commit_scheduled") == []
    (entry,) = read_log(manifest_run, store)
    assert entry.fallback_triggered is True and entry.actions == ()
    assert bridge.fallbacks[0].held is True


# --------------------------------------------------------------------------
# Stage order and the Control Blackboard handoff inside one instant
# --------------------------------------------------------------------------


def test_stages_of_one_instant_run_in_dag_order_and_share_the_blackboard(
    store: SqliteArtifactStore,
) -> None:
    order: list[tuple[str, float, int | None]] = []
    topic = "spectrum_occupancy"

    def seen_tick(batch: Batch) -> int | None:
        value = batch.blackboard.get(B_RF0, {}).get(topic)
        return None if value is None else value["tick"]

    def sense(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        order.append(("sense", batch.sim_time_s, seen_tick(batch)))
        value = {"tick": len(order)}
        return (
            {},
            {},
            {target: {topic: value} for target in batch.targets if target.startswith("iface:")},
        )

    def estimate(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        order.append(("estimate", batch.sim_time_s, seen_tick(batch)))
        return {}, {}, {}

    def consume(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        order.append(("consume", batch.sim_time_s, seen_tick(batch)))
        state = batch.states["central"]
        state["ticks"] = state.get("ticks", 0) + 1
        action = ControlAction(
            target_id=A_RF0,
            knob_writes={TX_POWER: 20.0 + state["ticks"]},
            reason="followed sensing",
        )
        return {A_RF0: action}, {"central": state}, {}

    everywhere = ControlScope(all_nodes=True)
    sensing = control_manifest("sense", stage="sensing", writes_topics=(topic,))
    mid = control_manifest("mid", stage="estimate", reads_topics=(topic,)).model_copy(
        update={
            "stage": StagePlacement(
                stage_name="estimate", after=("sensing",), before=("spectrum_control",)
            )
        }
    )
    consumer = control_manifest(
        "consume", stage="spectrum_control", writes_knobs=(TX_POWER,), reads_topics=(topic,)
    )
    builder = plain_link(duration_s=0.25)
    builder.with_control("sense", sensing, scope=everywhere, trigger=periodic(100.0))
    builder.with_control("estimate", mid, scope=everywhere, trigger=periodic(100.0))
    builder.with_control(
        "consume", consumer, scope=ControlScope(node_ids=("a",)), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(sensing, mid, consumer)), store)
    bridge = TickBatchedControlBridge(
        plan,
        registry(sensing, mid, consumer),
        plugins={
            ("sense", "1.0.0"): RecordingPolicy(answer=sense),
            ("mid", "1.0.0"): RecordingPolicy(answer=estimate),
            ("consume", "1.0.0"): RecordingPolicy(answer=consume),
        },
    )

    manifest_run = run(plan, store, hook=bridge)

    assert order == [
        # (stage, instant, tick of the topic value the stage saw when it ran)
        ("sense", 0.0, None),  # sensing reads the board as it was: nothing written yet
        ("estimate", 0.0, 1),  # a later stage reads what sensing wrote at this very instant
        ("consume", 0.0, 1),
        ("sense", 0.1, 1),  # nobody reads its own writes: sensing still sees the previous tick
        ("estimate", 0.1, 4),
        ("consume", 0.1, 4),
        ("sense", 0.2, 4),
        ("estimate", 0.2, 7),
        ("consume", 0.2, 7),
    ]
    assert [
        (event.payload["apply_at_s"], event.payload["value"])
        for event in events_of(manifest_run, store, "knob_commit_applied")
    ] == [
        (0.0, 21.0),
        (0.1, 22.0),
        (0.2, 23.0),
    ]
    # One value per (target, topic) slot: the last write of the run is what the board holds.
    assert bridge.blackboard.get(B_RF0, topic) == {"tick": 7}
    # The archived log is in its canonical (time, stage name) order; the hook's own list keeps
    # the order the stages actually ran in.
    assert [(entry.stage_name, entry.instance_id) for entry in read_log(manifest_run, store)] == [
        (stage, instance)
        for _ in range(3)
        for stage, instance in (
            ("estimate", "estimate"),
            ("sensing", "sense"),
            ("spectrum_control", "consume"),
        )
    ]
    assert [(e.stage_name, e.instance_id) for e in bridge.replay_entries()][:3] == [
        ("sensing", "sense"),
        ("estimate", "estimate"),
        ("spectrum_control", "consume"),
    ]


# --------------------------------------------------------------------------
# Construction-time refusals
# --------------------------------------------------------------------------


def test_a_manifest_that_is_not_the_one_the_plan_locked_is_refused(
    store: SqliteArtifactStore,
) -> None:
    from wsim.contracts import ArtifactIntegrityError

    manifest = control_manifest("power.step", stage="spectrum_control", writes_knobs=(TX_POWER,))
    builder = plain_link(duration_s=0.1).with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",))
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    replaced = manifest.model_copy(update={"timeout_ms": 1})

    with pytest.raises(ArtifactIntegrityError) as exc_info:
        TickBatchedControlBridge(
            plan, registry(replaced), plugins={("power.step", "1.0.0"): RecordingPolicy()}
        )

    assert exc_info.value.http_status == 409
    assert exc_info.value.details["reason"] == "locked_manifest_mismatch"


def test_an_in_process_plugin_without_an_implementation_is_not_found(
    store: SqliteArtifactStore,
) -> None:
    from wsim.contracts import ResourceNotFoundError

    manifest = control_manifest("power.step", stage="spectrum_control", writes_knobs=(TX_POWER,))
    builder = plain_link(duration_s=0.1).with_control(
        "power", manifest, scope=ControlScope(node_ids=("a",))
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    with pytest.raises(ResourceNotFoundError, match="no implementation"):
        TickBatchedControlBridge(plan, registry(manifest), plugins={})


def test_a_knob_value_that_breaks_the_knob_schema_is_refused_before_the_engine_sees_it(
    store: SqliteArtifactStore,
) -> None:
    manifest = control_manifest("mcs.set", stage="resource_schedule", writes_knobs=(MCS,))
    builder = plain_link(duration_s=0.1).with_control(
        "mcs", manifest, scope=ControlScope(node_ids=("a",))
    )

    def answer(batch: Batch) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        return (
            {A_RF0: ControlAction(target_id=A_RF0, knob_writes={MCS: -3}, reason="bogus")},
            {},
            {},
        )

    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    engine = CommitSpy()
    bridge = TickBatchedControlBridge(
        plan, registry(manifest), plugins={("mcs.set", "1.0.0"): RecordingPolicy(answer=answer)}
    )
    runner = SimulationRunner()

    with pytest.raises(SchemaValidationError, match="radio.mcs"):
        runner(plan, engine, store, control_hook=bridge)

    assert runner.history[-1] is RunnerState.RUN_FAILED
    assert engine.commits == []  # refused by the bridge: the engine was never asked
