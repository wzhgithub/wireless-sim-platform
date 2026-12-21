"""``ScopedControlBlackboard``: single writer per ``(target_id, topic)``, immutable snapshots."""

from __future__ import annotations

import pytest

from wsim.compiler import blackboard_owner_key, interface_target_id
from wsim.contracts import (
    BuildPlan,
    ControlScope,
    SchemaValidationError,
    SingleWriterConflictError,
)
from wsim.contracts.errors import WsimError
from wsim.runtime import ScopedControlBlackboard

from .support import ScenarioBuilder, compile_plan, control_manifest, registry, terminal_profile

TOPIC = "spectrum_occupancy"
OTHER_TOPIC = "power_plan"
ALPHA = ControlScope(node_ids=("a",))
BRAVO = ControlScope(node_ids=("b",))
A_RF0 = interface_target_id("a", "rf0")
B_RF0 = interface_target_id("b", "rf0")


def two_writer_plan() -> BuildPlan:
    """Two sensing instances that own the same topic on disjoint nodes, plus a power planner."""
    builder = ScenarioBuilder("blackboard", duration_s=0.2).with_profiles(terminal_profile())
    builder.with_node("a", "terminal", (0.0, 0.0, 1.5))
    builder.with_node("b", "terminal", (60.0, 0.0, 1.5))
    sensing = control_manifest("sensing.node", stage="sensing", writes_topics=(TOPIC,))
    planner = control_manifest("plan.node", stage="spectrum_control", writes_topics=(OTHER_TOPIC,))
    builder.with_control("alpha-sensing", sensing, scope=ALPHA)
    builder.with_control("bravo-sensing", sensing, scope=BRAVO)
    builder.with_control("alpha-plan", planner, scope=ALPHA)
    return compile_plan(builder.build(), registry(sensing, planner))


def test_the_blackboard_takes_its_owners_from_the_build_plan() -> None:
    plan = two_writer_plan()

    blackboard = ScopedControlBlackboard.for_plan(plan)

    assert blackboard.owner_of(A_RF0, TOPIC) == "alpha-sensing"
    assert blackboard.owner_of(B_RF0, TOPIC) == "bravo-sensing"
    assert blackboard.owner_of(A_RF0, OTHER_TOPIC) == "alpha-plan"
    assert blackboard.owners == plan.scoped_blackboard_owners
    assert set(plan.scoped_blackboard_owners) == {
        blackboard_owner_key(A_RF0, TOPIC),
        blackboard_owner_key(B_RF0, TOPIC),
        blackboard_owner_key("node:a", TOPIC),
        blackboard_owner_key("node:b", TOPIC),
        blackboard_owner_key(A_RF0, OTHER_TOPIC),
        blackboard_owner_key("node:a", OTHER_TOPIC),
    }


def test_only_the_owner_of_a_target_topic_pair_may_write_it() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())

    blackboard.write("alpha-sensing", A_RF0, TOPIC, {"jammed": True})

    assert blackboard.get(A_RF0, TOPIC) == {"jammed": True}
    assert blackboard.get(B_RF0, TOPIC) is None
    assert blackboard.get(B_RF0, TOPIC, default={}) == {}


@pytest.mark.parametrize(
    ("instance_id", "target_id", "topic", "owner"),
    [
        ("bravo-sensing", A_RF0, TOPIC, "alpha-sensing"),  # another instance owns the slot
        ("alpha-sensing", B_RF0, TOPIC, "bravo-sensing"),  # the writer reaches outside its scope
        ("alpha-plan", A_RF0, TOPIC, "alpha-sensing"),  # it owns another topic on this target
        ("alpha-sensing", A_RF0, "undeclared_topic", None),  # nobody owns an undeclared topic
        ("nobody", A_RF0, TOPIC, "alpha-sensing"),
    ],
    ids=["foreign-owner", "outside-scope", "other-topic", "undeclared", "unknown-instance"],
)
def test_a_write_by_any_other_instance_is_a_single_writer_conflict(
    instance_id: str, target_id: str, topic: str, owner: str | None
) -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())

    with pytest.raises(SingleWriterConflictError) as exc_info:
        blackboard.write(instance_id, target_id, topic, {"jammed": True})

    error: WsimError = exc_info.value
    assert error.http_status == 422
    assert error.error_code == "SINGLE_WRITER_CONFLICT"
    assert error.details["claimant"] == instance_id
    assert error.details["owner"] == owner
    assert error.details["topic"] == topic
    assert error.details["target_id"] == target_id
    # The rejected value never reached the store.
    assert blackboard.get(target_id, topic) is None


def test_a_batch_of_writes_is_all_or_nothing() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())

    with pytest.raises(SingleWriterConflictError):
        blackboard.commit(
            "alpha-sensing",
            {A_RF0: {TOPIC: {"jammed": True}}, B_RF0: {TOPIC: {"jammed": False}}},
        )

    assert blackboard.snapshot() == {}


def test_a_write_must_address_a_topic_of_a_target() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())

    # A scalar is a legitimate value; what is malformed is a batch that is not {target: {topic: v}}.
    with pytest.raises(SchemaValidationError, match="target_id"):
        blackboard.commit("alpha-sensing", {"not-a-mapping"})  # type: ignore[arg-type]
    with pytest.raises(SchemaValidationError, match="map a topic"):
        blackboard.commit("alpha-sensing", {A_RF0: [TOPIC]})
    with pytest.raises(SchemaValidationError, match="non-empty string"):
        blackboard.commit("alpha-sensing", {A_RF0: {"": 1}})
    with pytest.raises(SchemaValidationError, match="non-empty string"):
        blackboard.commit("alpha-sensing", {A_RF0: {5: 1}})
    with pytest.raises(SchemaValidationError, match="snapshot"):
        blackboard.restore({A_RF0: "not-a-mapping"})
    assert blackboard.snapshot() == {}


def test_values_are_isolated_from_the_objects_a_plugin_handled_over_and_receives() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())
    estimate = {"jammed": True, "bands_hz": [2.39e9, 2.41e9]}

    blackboard.write("alpha-sensing", A_RF0, TOPIC, estimate)
    estimate["jammed"] = False  # the writer mutates its own object afterwards
    received = blackboard.get(A_RF0, TOPIC)
    assert received == {"jammed": True, "bands_hz": [2.39e9, 2.41e9]}
    received["bands_hz"].append(2.5e9)  # the reader mutates what it was handed
    assert blackboard.get(A_RF0, TOPIC) == {"jammed": True, "bands_hz": [2.39e9, 2.41e9]}


def test_a_stage_snapshot_is_immutable_and_later_writes_do_not_leak_into_it() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())
    blackboard.write("alpha-sensing", A_RF0, TOPIC, {"tick": 1})

    stage = blackboard.stage_snapshot()
    blackboard.write("alpha-sensing", A_RF0, TOPIC, {"tick": 2})

    assert stage.get(A_RF0, TOPIC) == {"tick": 1}
    assert stage.snapshot() == {A_RF0: {TOPIC: {"tick": 1}}}
    assert blackboard.get(A_RF0, TOPIC) == {"tick": 2}
    # The snapshot handed to a plugin exposes the read-only contract and nothing else.
    assert not hasattr(stage, "write") and not hasattr(stage, "commit")


def test_snapshot_is_a_copy_and_lists_only_what_was_written() -> None:
    blackboard = ScopedControlBlackboard.for_plan(two_writer_plan())
    blackboard.write("bravo-sensing", B_RF0, TOPIC, {"jammed": False})

    snapshot = blackboard.snapshot()
    snapshot[B_RF0][TOPIC]["jammed"] = True

    assert blackboard.get(B_RF0, TOPIC) == {"jammed": False}
    assert list(blackboard.snapshot()) == [B_RF0]


def test_a_restored_snapshot_reproduces_the_state_of_a_replayed_log() -> None:
    live = ScopedControlBlackboard.for_plan(two_writer_plan())
    live.write("alpha-sensing", A_RF0, TOPIC, {"jammed": True})
    live.write("bravo-sensing", B_RF0, TOPIC, {"jammed": False})

    replayed = ScopedControlBlackboard.for_plan(two_writer_plan())
    replayed.restore(live.snapshot())

    assert replayed.snapshot() == live.snapshot()
    # Restoring is a load of already-authorised state: it is owned exactly as before.
    assert replayed.owner_of(A_RF0, TOPIC) == "alpha-sensing"
    with pytest.raises(SingleWriterConflictError):
        replayed.write("bravo-sensing", A_RF0, TOPIC, {"jammed": False})


def test_two_blackboards_never_share_state() -> None:
    plan = two_writer_plan()
    first = ScopedControlBlackboard.for_plan(plan)
    second = ScopedControlBlackboard.for_plan(plan)

    first.write("alpha-sensing", A_RF0, TOPIC, {"jammed": True})

    assert second.snapshot() == {}
    assert first.snapshot() != second.snapshot()
