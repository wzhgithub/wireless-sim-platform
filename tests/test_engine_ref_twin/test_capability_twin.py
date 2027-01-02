"""The reference ``Engine Capability Manifest`` grows for the Digital Twin without losing anything.

Seam S1: the four ``Engine Primitive`` the Digital Twin and the appearance line added, and the
mobility of an orbit and the channel of TR 38.811 that the satellite line added (ADR-0015),
compile through ``compile_scenario`` and their parameters are refused there when invalid; Seam S2:
a scenario naming each of the first four runs on
``ReferenceDiscreteEventAdapter``.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_engine_and_golden_phy.support import MAC_FAILURES, PHY_FAILURES, ScenarioBuilder

from wsim.compiler import compile_scenario, validate_against_schema
from wsim.contracts import (
    ApplyBoundary,
    CapabilityMismatchError,
    DirtyGraphKind,
    KnobTargetLevel,
    ModelSpecRef,
    NodeRole,
    PrimitiveCategory,
    SchemaValidationError,
)
from wsim.engine_ref import reference_capability_manifest

from .support import SHORT_PACKET_BYTES, access_profile, prepared

#: The sixteen primitives the engine published before the Digital Twin, untouched.
LEGACY_PRIMITIVES = {
    "mac.tdma.v1": PrimitiveCategory.MAC,
    "mac.csma.v1": PrimitiveCategory.MAC,
    "mac.tx_only.v1": PrimitiveCategory.MAC,
    "prop.log_distance.v1": PrimitiveCategory.CHANNEL,
    "prop.free_space.v1": PrimitiveCategory.CHANNEL,
    "prop.passthrough.v1": PrimitiveCategory.CHANNEL,
    "ant.isotropic.v1": PrimitiveCategory.ANTENNA,
    "ant.directional.v1": PrimitiveCategory.ANTENNA,
    "mob.static.v1": PrimitiveCategory.MOBILITY,
    "mob.linear.v1": PrimitiveCategory.MOBILITY,
    "traffic.cbr.v1": PrimitiveCategory.TRAFFIC,
    "traffic.poisson.v1": PrimitiveCategory.TRAFFIC,
    "jammer.barrage.v1": PrimitiveCategory.JAMMER,
    "jammer.pulsed.v1": PrimitiveCategory.JAMMER,
    "fault.node_outage.v1": PrimitiveCategory.FAULT,
    "fault.link_outage.v1": PrimitiveCategory.FAULT,
}

NEW_PRIMITIVES = {
    "mob.waypoints.v1": PrimitiveCategory.MOBILITY,
    "prop.doppler_fast_fading.v1": PrimitiveCategory.CHANNEL,
    "mac.prb_ofdma.v1": PrimitiveCategory.MAC,
    # The appearance line (Q37, Q38): the uplink a station grants its terminals.
    "mac.ul_grant.v1": PrimitiveCategory.MAC,
    # Satellites (ADR-0015): the mobility of an orbit, built per node from the constellation,
    # and the channel of TR 38.811 between a satellite and the ground.
    "mob.orbit.v1": PrimitiveCategory.MOBILITY,
    "prop.ntn_38_811.v1": PrimitiveCategory.CHANNEL,
    "mob.trajectory_trace.v1": PrimitiveCategory.MOBILITY,
    "mob.random_waypoint.v1": PrimitiveCategory.MOBILITY,
    "traffic.on_off.v1": PrimitiveCategory.TRAFFIC,
}

#: The three opt-in primitives of the M4 pure modules (M4-T05), declared beside the others and
#: built each by its own builder: no preset names them, and they ask for what they read, so they
#: are not held to the rule that their defaults satisfy them.
OPT_IN_PRIMITIVES = {
    "prop.ntn_rain.v1": PrimitiveCategory.CHANNEL,
    "prop.terrain_dem.v1": PrimitiveCategory.CHANNEL,
    "interf.ew_profile.v1": PrimitiveCategory.JAMMER,
}

LEGACY_OBSERVABLES = {
    "sinr_db",
    "interference_dbm",
    "noise_dbm",
    "rx_power_dbm",
    "queue_depth",
    "packet_error_ratio",
    "center_freq_hz",
    "tx_power_dbm",
    "logical_neighbors",
    "interference_couplings",
}

NEW_OBSERVABLES = {
    "neighbor_rsrp_dbm",
    "serving_node_id",
    "prb_used",
    "prb_utilization",
    "position_m",
    "velocity_mps",
    # Satellites (ADR-0015): what a node on the ground observes of the satellites it is linked to.
    "satellite_elevation_deg",
    "satellite_slant_range_m",
    "satellite_one_way_delay_s",
    "satellite_carrier_doppler_shift_hz",
    "satellite_carrier_doppler_residual_hz",
    "satellite_visible",
    # The beams and the handover between satellites (ADR-0015, "Beams"; Q32, Q51): the power
    # received from each satellite observed, the beam the node stands in, the satellite that
    # serves it, and its two counts of handovers kept apart.
    "satellite_rx_power_dbm",
    "satellite_beam_index",
    "serving_satellite_node_id",
    "beam_handover_count",
    "satellite_handover_count",
    # The Regenerative Payload (ADR-0015, "Inter-satellite links and their routing"): the rule's
    # route from each satellite the node is linked to to a Feeder Station.
    "satellite_feeder_hops",
    "satellite_route_delay_s",
    # The timing of the radio interface (Release 17; ADR-0015, "The timing of the radio interface"):
    # the timing advance and its components, the scheduling offset, and the HARQ processes of an
    # interface that declares the timing.
    "satellite_timing_advance_s",
    "satellite_timing_advance_common_s",
    "satellite_timing_advance_specific_s",
    "satellite_timing_advance_residual_s",
    "satellite_k_offset_slots",
    "harq_processes_busy",
    "harq_feedback_wait_s",
}

LEGACY_KNOBS = {
    "radio.center_freq_hz": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "radio.tx_power_dbm": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "radio.mcs": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.NONE,),
    ),
    "antenna.pointing_az_deg": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "tdma.slot_table": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
    ),
    "routing.next_hop": (
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
    ),
    "jammer.enabled": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
}

NEW_KNOBS = {
    "node.enabled": (
        KnobTargetLevel.NODE,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        (DirtyGraphKind.LOGICAL_GRAPH, DirtyGraphKind.INTERFERENCE_GRAPH),
    ),
    "mac.prb_scheduler": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.NONE,),
    ),
    "antenna.pointing_el_deg": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "antenna.beam_target": (
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
}


def knobs_of() -> dict[str, Any]:
    return {knob.knob_id: knob for knob in reference_capability_manifest().knobs}


def test_the_manifest_keeps_its_sixteen_primitives_and_adds_nine() -> None:
    manifest = reference_capability_manifest()

    declared = {item.primitive_id: (item.category, item.version) for item in manifest.primitives}

    assert len(declared) == 28
    assert {name: value[0] for name, value in declared.items()} == {
        **LEGACY_PRIMITIVES,
        **NEW_PRIMITIVES,
        **OPT_IN_PRIMITIVES,
    }
    assert {value[1] for value in declared.values()} == {"1.0.0"}


def test_the_manifest_keeps_its_ten_observables_and_adds_nineteen() -> None:
    manifest = reference_capability_manifest()

    assert set(manifest.observables) >= LEGACY_OBSERVABLES
    assert set(manifest.observables) == LEGACY_OBSERVABLES | NEW_OBSERVABLES


def test_the_manifest_keeps_its_seven_knobs_and_adds_two() -> None:
    knobs = knobs_of()

    for knob_id, (level, boundary, dirty) in {**LEGACY_KNOBS, **NEW_KNOBS}.items():
        assert knobs[knob_id].target_level is level, knob_id
        assert knobs[knob_id].apply_boundary is boundary, knob_id
        assert knobs[knob_id].dirty_graphs == dirty, knob_id
    assert set(knobs) == set(LEGACY_KNOBS) | set(NEW_KNOBS)


def test_the_new_observables_refuse_values_of_the_wrong_shape() -> None:
    observables = reference_capability_manifest().observables

    for name, good, bad in (
        ("neighbor_rsrp_dbm", {"bs1": -80.5}, {"bs1": "loud"}),
        ("serving_node_id", "bs1", 7),
        ("serving_node_id", None, ["bs1"]),
        ("prb_used", 12, 12.5),
        ("prb_utilization", 0.25, 1.5),
        ("position_m", [1.0, 2.0, 3.0], [1.0, 2.0]),
        ("velocity_mps", [0.0, -1.5, 0.25], "north"),
        ("satellite_elevation_deg", {"sat-1": 48.25, "sat-2": -12.0}, {"sat-1": 91.0}),
        ("satellite_slant_range_m", {"sat-1": 1_815_078.8}, {"sat-1": -1.0}),
        ("satellite_one_way_delay_s", {"sat-1": 0.006054}, {"sat-1": "late"}),
        ("satellite_carrier_doppler_shift_hz", {"sat-1": -43210.5}, {"sat-1": "fast"}),
        (
            "satellite_carrier_doppler_residual_hz",
            {"sat-1": 0.0, "sat-2": -120.5},
            {"sat-1": "left"},
        ),
        ("satellite_visible", {"sat-1": True, "sat-2": False}, {"sat-1": "yes"}),
    ):
        validate_against_schema(good, observables[name], subject=f"a {name} of the right shape")
        with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
            validate_against_schema(bad, observables[name], subject=f"a {name} of a wrong shape")


def test_the_new_knobs_refuse_values_of_the_wrong_shape() -> None:
    knobs = knobs_of()

    validate_against_schema(False, knobs["node.enabled"].value_json_schema, subject="node.enabled")
    with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
        validate_against_schema("off", knobs["node.enabled"].value_json_schema, subject="enabled")
    for scheduler in ("rr", "pf", "priority"):
        validate_against_schema(
            scheduler, knobs["mac.prb_scheduler"].value_json_schema, subject="mac.prb_scheduler"
        )
    with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
        validate_against_schema(
            "fifo", knobs["mac.prb_scheduler"].value_json_schema, subject="mac.prb_scheduler"
        )


def test_a_routing_override_may_name_every_destination_and_carry_a_reason() -> None:
    value_schema = knobs_of()["routing.next_hop"].value_json_schema

    for value in (
        {"dst_node_id": "g0", "next_hop_node_id": "bs2"},
        {"dst_node_id": "*", "next_hop_node_id": "bs2"},
        {"dst_node_id": "*", "next_hop_node_id": "bs2", "reason": "event A3"},
        {"dst_node_id": "g0", "next_hop_node_id": None},
    ):
        validate_against_schema(value, value_schema, subject="a routing.next_hop value")
    for value in ({"dst_node_id": "*"}, {"dst_node_id": "", "next_hop_node_id": "bs2"}):
        with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
            validate_against_schema(value, value_schema, subject="a routing.next_hop value")


def test_every_new_primitive_is_a_closed_schema_that_its_defaults_satisfy() -> None:
    """A new primitive accepts the empty parameters an official preset names it with, as every
    primitive outside the five that cannot do without parameters does, and refuses an unknown
    one."""
    for primitive in reference_capability_manifest().primitives:
        if primitive.primitive_id not in NEW_PRIMITIVES:
            continue
        schema = primitive.params_json_schema

        assert schema["type"] == "object", primitive.primitive_id
        assert schema["additionalProperties"] is False, primitive.primitive_id
        validate_against_schema({}, schema, subject=f"params of {primitive.primitive_id}")
        with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
            validate_against_schema({"__unknown__": 1}, schema, subject=primitive.primitive_id)


def link_scenario(
    *,
    mobility: str = "mob.static.v1",
    mobility_params: dict[str, Any] | None = None,
    propagation: str = "prop.log_distance.v1",
    propagation_params: dict[str, Any] | None = None,
    stack: str = "mac.tdma.v1",
    stack_params: dict[str, Any] | None = None,
    receiver_role: NodeRole = NodeRole.TERMINAL,
) -> Any:
    """One link ``a -> b`` whose profiles, environment and MAC name the given primitives.

    The MAC is mounted on both ends, so the sender's interface is the one that schedules — unless
    the receiver is a station (``receiver_role``), which then schedules for both.
    """
    builder = ScenarioBuilder("new-primitive", duration_s=0.2)
    builder.with_propagation(propagation, **(propagation_params or {"exponent": 3.0}))
    builder.with_profiles(
        access_profile(
            "sender",
            mobility=mobility,
            mobility_params=mobility_params,
            stack=stack,
            stack_params=stack_params,
        ),
        access_profile("receiver", receiver_role, stack=stack, stack_params=stack_params),
    )
    builder.with_node("a", "sender", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "receiver", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=500.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    return builder.build()


WAYPOINTS = {"waypoints_m": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]], "speed_mps": 1.0}


@pytest.mark.parametrize(
    ("scenario", "where"),
    [
        (
            link_scenario(
                mobility="mob.waypoints.v1", mobility_params={"waypoints_m": [[0, 0, 0]]}
            ),
            "mobility",
        ),
        (
            link_scenario(
                mobility="mob.waypoints.v1",
                mobility_params={**WAYPOINTS, "waypoints_m": [[0, 0], [10, 0]]},
            ),
            "mobility",
        ),
        (
            link_scenario(
                mobility="mob.waypoints.v1", mobility_params={**WAYPOINTS, "speed_mps": -1.0}
            ),
            "mobility",
        ),
        (
            link_scenario(
                mobility="mob.waypoints.v1", mobility_params={**WAYPOINTS, "dwell_s": -0.5}
            ),
            "mobility",
        ),
        (
            link_scenario(
                propagation="prop.doppler_fast_fading.v1", propagation_params={"exponent": 0.5}
            ),
            "environment.propagation",
        ),
        (
            link_scenario(
                propagation="prop.doppler_fast_fading.v1", propagation_params={"exponent": 7.0}
            ),
            "environment.propagation",
        ),
        (
            link_scenario(
                propagation="prop.doppler_fast_fading.v1",
                propagation_params={"coherence_scale": 0.0},
            ),
            "environment.propagation",
        ),
        (
            link_scenario(stack="mac.prb_ofdma.v1", stack_params={"scheduler": "fifo"}),
            "protocol_stack",
        ),
        (link_scenario(stack="mac.prb_ofdma.v1", stack_params={"total_prbs": 0}), "protocol_stack"),
        (
            link_scenario(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": 0.0}),
            "protocol_stack",
        ),
        (
            link_scenario(stack="mac.prb_ofdma.v1", stack_params={"max_tx_attempts": 0}),
            "protocol_stack",
        ),
        (
            link_scenario(stack="mac.ul_grant.v1", stack_params={"scheduler": "priority"}),
            "protocol_stack",
        ),
        (link_scenario(stack="mac.ul_grant.v1", stack_params={"total_prbs": 0}), "protocol_stack"),
        (
            link_scenario(stack="mac.ul_grant.v1", stack_params={"slot_duration_s": 0.0}),
            "protocol_stack",
        ),
        (
            link_scenario(stack="mac.ul_grant.v1", stack_params={"max_tx_attempts": 0}),
            "protocol_stack",
        ),
    ],
    ids=[
        "one-waypoint",
        "two-coordinates",
        "negative-speed",
        "negative-dwell",
        "exponent-below-one",
        "exponent-above-six",
        "zero-coherence-scale",
        "unknown-scheduler",
        "no-prbs",
        "zero-slot",
        "zero-attempts",
        "granted-priority-order",
        "granted-no-prbs",
        "granted-zero-slot",
        "granted-zero-attempts",
    ],
)
def test_invalid_parameters_of_a_new_primitive_are_refused_at_compile_time(
    scenario: Any, where: str
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        compile_scenario(scenario, reference_capability_manifest())

    assert where in str(refused.value.details["where"]), refused.value.details


@pytest.mark.parametrize(
    ("primitive_id", "scenario"),
    [
        (
            "mob.waypoints.v1",
            link_scenario(
                mobility="mob.waypoints.v1", mobility_params={**WAYPOINTS, "speed_mps": 10.0}
            ),
        ),
        (
            "prop.doppler_fast_fading.v1",
            link_scenario(
                mobility="mob.linear.v1",
                mobility_params={"velocity_mps": [1.0, 0.0, 0.0]},
                propagation="prop.doppler_fast_fading.v1",
            ),
        ),
        (
            "mac.prb_ofdma.v1",
            link_scenario(
                stack="mac.prb_ofdma.v1", stack_params={"total_prbs": 20, "scheduler": "rr"}
            ),
        ),
        (
            "mac.ul_grant.v1",
            link_scenario(
                stack="mac.ul_grant.v1",
                stack_params={"total_prbs": 20, "scheduler": "pf"},
                receiver_role=NodeRole.GATEWAY,
            ),
        ),
    ],
)
def test_every_new_primitive_compiles_and_runs_on_the_reference_engine(
    primitive_id: str, scenario: Any
) -> None:
    plan = compile_scenario(scenario, reference_capability_manifest())

    assert primitive_id in {
        slot.type for slot in ScenarioBuilder.model_slots(plan.expanded_scenario)
    }

    adapter = prepared(scenario)
    adapter.step_until(plan.expanded_scenario.duration_s)
    records = adapter.collect_results().packet_records

    assert records, primitive_id
    assert all(
        record.delivered_hop or record.failure_reason in MAC_FAILURES | PHY_FAILURES
        for record in records
    )


def test_the_identifier_the_compiler_pairs_a_station_and_its_terminals_by_is_the_engines() -> None:
    """The Scenario Compiler cannot import the engine, so it keeps the identifier of the MAC a
    station grants its uplink by of its own; it is the one the engine declares."""
    from wsim.compiler import STATION_GRANTED_UPLINK_MAC

    assert STATION_GRANTED_UPLINK_MAC == "mac.ul_grant.v1"
    assert STATION_GRANTED_UPLINK_MAC in {
        primitive.primitive_id for primitive in reference_capability_manifest().primitives
    }


def test_a_new_primitive_is_pinned_by_its_version() -> None:
    """A model slot names an exact ``type`` and ``version``: a ``1.1.0`` is not this engine's."""
    scenario = link_scenario(stack="mac.prb_ofdma.v1")
    receiver = scenario.node_profiles["receiver"]
    future = receiver.model_copy(
        update={
            "interfaces": (
                receiver.interfaces[0].model_copy(
                    update={
                        "protocol_stack": ModelSpecRef(
                            type="mac.prb_ofdma.v1", version="1.1.0", params={}
                        )
                    }
                ),
            )
        }
    )
    scenario = scenario.model_copy(
        update={"node_profiles": {**scenario.node_profiles, "receiver": future}}
    )

    with pytest.raises(CapabilityMismatchError, match="1.1.0"):
        compile_scenario(scenario, reference_capability_manifest())
