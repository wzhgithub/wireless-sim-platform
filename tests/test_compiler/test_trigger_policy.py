"""Low-frequency ``TriggerPolicy`` whitelist (Seam S1): raw per-packet triggers never compile."""

from __future__ import annotations

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    PluginKind,
    TriggerKind,
    TriggerPolicy,
    TriggerPolicyViolationError,
)

from .support import (
    POWER_PLUGIN_ID,
    TX_POWER_KNOB,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    physical_scenario,
    with_bindings,
)

WINDOWED = TriggerKind.WINDOWED_EVENT
PERIODIC = TriggerKind.PERIODIC
FRAME_BOUNDARY = TriggerKind.FRAME_BOUNDARY


def compile_with_trigger(trigger: TriggerPolicy | None) -> BuildPlan:
    manifest = control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=(TX_POWER_KNOB,)
    )
    binding = control_binding("power_control", POWER_PLUGIN_ID, trigger=trigger)
    return compile_scenario(
        with_bindings(physical_scenario(), binding),
        engine_manifest(),
        plugins={(POWER_PLUGIN_ID, "1.0.0"): manifest},
    )


def expect_violation(trigger: TriggerPolicy | None) -> TriggerPolicyViolationError:
    with pytest.raises(TriggerPolicyViolationError) as exc_info:
        compile_with_trigger(trigger)
    error = assert_error(exc_info, "TRIGGER_POLICY_VIOLATION", 422)
    assert "power_control" in error.message
    return error


def test_windowed_event_without_a_cooldown_is_rejected() -> None:
    # A cooldown is what bounds an event trigger's rate; without one it is a raw callback.
    error = expect_violation(
        TriggerPolicy(kind=WINDOWED, event_kind="on_packet_rx", min_cooldown_ms=None)
    )

    assert "min_cooldown_ms" in error.message


@pytest.mark.parametrize(
    "event_kind",
    [
        "per_packet",
        "on_packet_rx",
        "packet_rx",
        "on_pkt_tx",
        "RxPacket",
        "perpacket",
        "packet_tx_window",
        "each_packet_decoded",
        "on_packets_received",
    ],
)
def test_raw_per_packet_event_kinds_are_rejected_even_with_a_cooldown(event_kind: str) -> None:
    # The word "window" does not redeem a name whose shape is still a per-packet callback.
    error = expect_violation(
        TriggerPolicy(kind=WINDOWED, event_kind=event_kind, min_cooldown_ms=100.0)
    )

    assert "per-packet" in error.message
    assert error.details["event_kind"] == event_kind


@pytest.mark.parametrize(
    "trigger",
    [
        TriggerPolicy(kind=PERIODIC),
        TriggerPolicy(kind=PERIODIC, event_kind="frame_start"),
        TriggerPolicy(kind=FRAME_BOUNDARY, event_kind="per_packet"),
    ],
    ids=[
        "periodic-without-interval",
        "periodic-ignoring-event-kind",
        "frame-boundary-packet-event",
    ],
)
def test_whitelist_is_enforced_per_trigger_kind(trigger: TriggerPolicy) -> None:
    error = expect_violation(trigger)

    assert error.details["trigger_kind"] == trigger.kind.value


@pytest.mark.parametrize("event_kind", [None, "", "   "])
def test_windowed_event_requires_a_non_empty_event_kind(event_kind: str | None) -> None:
    error = expect_violation(
        TriggerPolicy(kind=WINDOWED, event_kind=event_kind, min_cooldown_ms=50.0)
    )

    assert "event_kind" in error.message


def test_control_policy_binding_without_any_trigger_is_rejected() -> None:
    # No trigger means no declared decision point: never an implicit per-tick callback.
    error = expect_violation(None)

    assert "no TriggerPolicy" in error.message


@pytest.mark.parametrize(
    "event_kind",
    [
        "jamming_detected",
        "sinr_window_below_threshold",
        "packet_delivery_ratio_below_threshold",
        "packets_in_window_exceeded",
        "packet_loss_window_exceeded",
        "packet_error_rate_below_threshold",
    ],
)
def test_windowed_aggregate_events_with_a_cooldown_compile(event_kind: str) -> None:
    # A statistic over packets in a window is evaluated once per window, not once per packet.
    trigger = TriggerPolicy(kind=WINDOWED, event_kind=event_kind, min_cooldown_ms=250.0)

    plan = compile_with_trigger(trigger)

    assert plan.expanded_scenario.plugin_bindings["power_control"].trigger == trigger


@pytest.mark.parametrize(
    "trigger",
    [
        TriggerPolicy(kind=PERIODIC, interval_ms=100.0),
        TriggerPolicy(kind=FRAME_BOUNDARY),
    ],
    ids=["periodic", "frame-boundary"],
)
def test_periodic_and_frame_boundary_triggers_compile(trigger: TriggerPolicy) -> None:
    plan = compile_with_trigger(trigger)

    assert plan.expanded_scenario.plugin_bindings["power_control"].trigger == trigger


def test_triggers_of_non_control_plugins_are_not_policed() -> None:
    # Only CONTROL_POLICY invocations cross the Python/C++ control boundary, so a trigger
    # declared on another plugin kind is inert and is neither whitelisted nor scheduled.
    binding = control_binding(
        "reporter",
        POWER_PLUGIN_ID,
        trigger=TriggerPolicy(kind=WINDOWED, event_kind="on_packet_rx"),
    )
    analyzer = control_manifest(POWER_PLUGIN_ID, stage="spectrum_control").model_copy(
        update={"kind": PluginKind.ANALYZER}
    )

    plan = compile_scenario(
        with_bindings(physical_scenario(), binding),
        engine_manifest(),
        plugins={(POWER_PLUGIN_ID, "1.0.0"): analyzer},
    )

    scheduled = {instance for slot in plan.control_dag for instance in slot.instance_ids}
    assert "reporter" not in scheduled
    assert plan.scoped_knob_owners == {}
