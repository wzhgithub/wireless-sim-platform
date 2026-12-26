"""A number that is NaN or infinite is refused wherever a scenario, a policy or a ray can carry one.

JSON Schema counts ``NaN`` and infinity as numbers, and a comparison with ``NaN`` is false, so a
range in the schema lets one through. The builders of the new primitives, the handover policy and
the ray caster therefore check for themselves, and refuse with ``SchemaValidationError``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder

from plugins_examples.geometry_propagation import (
    GeometryPropagationMaterializer,
    trace_ray_occlusion,
)
from wsim.compiler import compile_scenario
from wsim.contracts import SchemaValidationError
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest

from .support import SHORT_PACKET_BYTES, access_profile, prepared, seeded_rng, two_cell_scenario
from .test_geometry_propagation import FREQUENCY_HZ, HALL
from .test_geometry_propagation import params as trace_params
from .test_handover_a3 import Drive, policy, terminal_view

NOT_A_NUMBER = float("nan")
INFINITE = float("inf")
WAYPOINTS = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]]
STRONG_NEIGHBOUR = {"bs1": -80.0, "bs2": -75.0}


def link(
    *,
    mobility: str = "mob.static.v1",
    mobility_params: dict[str, Any] | None = None,
    propagation: str = "prop.log_distance.v1",
    propagation_params: dict[str, Any] | None = None,
    stack: str = "mac.tdma.v1",
    stack_params: dict[str, Any] | None = None,
) -> Any:
    """One link whose profiles, environment and MAC take the given primitive parameters."""
    builder = ScenarioBuilder("not-finite", duration_s=0.1)
    builder.with_propagation(
        propagation,
        **({"exponent": 3.0} if propagation_params is None else propagation_params),
    )
    builder.with_profiles(
        access_profile(
            "sender",
            mobility=mobility,
            mobility_params=mobility_params,
            stack=stack,
            stack_params=stack_params,
        ),
        access_profile("receiver", stack=stack, stack_params=stack_params),
    )
    builder.with_node("a", "sender", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "receiver", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    return builder.build()


def build_world(scenario: Any) -> None:
    """Compile the scenario and build its world, as a run does before its first step."""
    plan = compile_scenario(scenario, reference_capability_manifest())
    ReferenceDiscreteEventAdapter().prepare(plan, {}, 42)


NOT_FINITE_CASES = [
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": [[NOT_A_NUMBER, 0.0, 0.0], [10.0, 0.0, 0.0]]},
        ),
        "waypoints_m",
    ),
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": [[INFINITE, 0.0, 0.0], [10.0, 0.0, 0.0]]},
        ),
        "waypoints_m",
    ),
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": WAYPOINTS, "speed_mps": NOT_A_NUMBER},
        ),
        "speed_mps",
    ),
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": WAYPOINTS, "speed_mps": INFINITE},
        ),
        "speed_mps",
    ),
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": WAYPOINTS, "dwell_s": NOT_A_NUMBER},
        ),
        "dwell_s",
    ),
    (
        link(
            mobility="mob.waypoints.v1",
            mobility_params={"waypoints_m": WAYPOINTS, "dwell_s": INFINITE},
        ),
        "dwell_s",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1", propagation_params={"exponent": NOT_A_NUMBER}
        ),
        "exponent",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1",
            propagation_params={"k_factor_db": NOT_A_NUMBER},
        ),
        "k_factor_db",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1", propagation_params={"k_factor_db": -INFINITE}
        ),
        "k_factor_db",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1",
            propagation_params={"reference_distance_m": INFINITE},
        ),
        "reference_distance_m",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1",
            propagation_params={"coherence_scale": NOT_A_NUMBER},
        ),
        "coherence_scale",
    ),
    (
        link(
            propagation="prop.doppler_fast_fading.v1",
            propagation_params={"reference_loss_db": NOT_A_NUMBER},
        ),
        "reference_loss_db",
    ),
    (
        link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": NOT_A_NUMBER}),
        "slot_duration_s",
    ),
    (link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": INFINITE}), "slot_duration_s"),
    (link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": 1e-9}), "slot_duration_s"),
    (link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": 0.00005}), "slot_duration_s"),
]
NOT_FINITE_IDS = [
    "waypoint-nan",
    "waypoint-inf",
    "speed-nan",
    "speed-inf",
    "dwell-nan",
    "dwell-inf",
    "exponent-nan",
    "k-factor-nan",
    "k-factor-neg-inf",
    "reference-distance-inf",
    "coherence-nan",
    "reference-loss-nan",
    "slot-nan",
    "slot-inf",
    "slot-one-nanosecond",
    "slot-fifty-microseconds",
]


@pytest.mark.parametrize(("scenario", "parameter"), NOT_FINITE_CASES, ids=NOT_FINITE_IDS)
def test_a_primitive_parameter_that_is_nan_or_infinite_is_refused(
    scenario: Any, parameter: str
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        build_world(scenario)

    assert parameter in refused.value.message, refused.value.message


def test_the_shortest_slot_is_a_tenth_of_a_millisecond() -> None:
    """A slot shorter than that schedules more events per second than a run can carry."""
    with pytest.raises(SchemaValidationError):
        build_world(link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": 1e-5}))

    shortest = prepared(link(stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": 1e-4}))
    shortest.step_until(0.05)

    assert shortest.collect_results().metrics_summary.total_hop_transmissions > 0


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"hysteresis_db": NOT_A_NUMBER}, "hysteresis_db"),
        ({"hysteresis_db": INFINITE}, "hysteresis_db"),
        ({"time_to_trigger_s": NOT_A_NUMBER}, "time_to_trigger_s"),
        ({"time_to_trigger_s": -1.0}, "time_to_trigger_s"),
        ({"time_to_trigger_s": INFINITE}, "time_to_trigger_s"),
        ({"min_time_of_stay_s": NOT_A_NUMBER}, "min_time_of_stay_s"),
        ({"min_time_of_stay_s": -0.5}, "min_time_of_stay_s"),
        ({"min_target_rsrp_dbm": NOT_A_NUMBER}, "min_target_rsrp_dbm"),
    ],
)
def test_the_handover_policy_refuses_a_parameter_that_is_not_a_usable_number(
    params: dict[str, Any], parameter: str
) -> None:
    with pytest.raises(SchemaValidationError, match=parameter):
        Drive(policy(), params).at(
            0.0, terminal_view(serving="bs1", rsrp=STRONG_NEIGHBOUR, at_s=0.0)
        )


def test_a_neighbour_whose_level_is_not_a_number_is_never_a_handover_target() -> None:
    drive = Drive(policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})

    for at_s in (0.0, 0.2, 0.4):
        found = drive.at(
            at_s,
            terminal_view(serving="bs1", rsrp={"bs1": -80.0, "bs2": NOT_A_NUMBER}, at_s=at_s),
        )

        assert found == []


def test_the_handover_policy_refuses_a_destination_that_is_not_a_name() -> None:
    for destination in ("", 7):
        with pytest.raises(SchemaValidationError, match="destination_node_id"):
            Drive(policy(), {"destination_node_id": destination}).at(
                0.0, terminal_view(serving="bs1", rsrp=STRONG_NEIGHBOUR, at_s=0.0)
            )


BAD_RAYS = [
    ((NOT_A_NUMBER, 0.0, 5.0), (100.0, 0.0, 5.0), FREQUENCY_HZ),
    ((INFINITE, 0.0, 5.0), (100.0, 0.0, 5.0), FREQUENCY_HZ),
    ((0.0, 0.0, 5.0), (100.0, -INFINITE, 5.0), FREQUENCY_HZ),
    ((0.0, 0.0), (100.0, 0.0, 5.0), FREQUENCY_HZ),
    ((0.0, 0.0, 5.0, 1.0), (100.0, 0.0, 5.0), FREQUENCY_HZ),
    ((0.0, 0.0, 5.0), (100.0, 0.0, 5.0), NOT_A_NUMBER),
    ((0.0, 0.0, 5.0), (100.0, 0.0, 5.0), INFINITE),
    ((0.0, 0.0, 5.0), (100.0, 0.0, 5.0), 0.0),
    ((0.0, 0.0, 5.0), (100.0, 0.0, 5.0), -FREQUENCY_HZ),
]


@pytest.mark.parametrize(("p0", "p1", "frequency_hz"), BAD_RAYS)
def test_a_ray_whose_endpoints_or_frequency_are_not_finite_numbers_is_refused(
    p0: Any, p1: Any, frequency_hz: float
) -> None:
    with pytest.raises(SchemaValidationError):
        trace_ray_occlusion(p0, p1, [HALL], frequency_hz=frequency_hz)


def test_a_trace_with_a_position_a_time_or_an_attenuation_that_is_not_finite_is_refused(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    good = trace_params()
    hall = HALL.model_dump(mode="json")

    def with_links(**changes: Any) -> dict[str, Any]:
        return {**good, **changes}

    broken = [
        with_links(frequency_hz=NOT_A_NUMBER),
        with_links(frequency_hz=INFINITE),
        with_links(sample_times_s=[0.0, INFINITE]),
        with_links(obstacles=[{**hall, "position_m": [50.0, NOT_A_NUMBER, 5.0]}]),
        with_links(obstacles=[{**hall, "size_m": [10.0, INFINITE, 10.0]}]),
        with_links(obstacles=[{**hall, "attenuation_db": INFINITE}]),
        with_links(obstacles=[{**hall, "attenuation_db": NOT_A_NUMBER}]),
        with_links(links=[{**good["links"][0], "src_position_m": [0.0, 0.0, NOT_A_NUMBER]}]),
        with_links(links=[{**good["links"][0], "dst_position_m": [INFINITE, 0.0, 1.5]}]),
    ]
    for parameters in broken:
        with pytest.raises(SchemaValidationError):
            GeometryPropagationMaterializer().materialize(parameters, {}, seeded_rng(), out_dir)

    with pytest.raises(SchemaValidationError, match="dst_position_m"):
        GeometryPropagationMaterializer().materialize(broken[-1], {}, seeded_rng(), out_dir)


def test_any_finite_number_is_taken_as_it_is() -> None:
    """What is refused is what cannot be computed with; a large but finite parameter stands."""
    adapter = prepared(
        two_cell_scenario(
            policy=False,
            traffic=False,
            propagation="prop.doppler_fast_fading.v1",
            coherence_scale=1e6,
        )
    )

    view = adapter.snapshot_views(["node:ue"])["node:ue"].extra

    assert all(math.isfinite(value) for value in view["position_m"])
    assert math.isfinite(view["neighbor_rsrp_dbm"]["bs1"])
