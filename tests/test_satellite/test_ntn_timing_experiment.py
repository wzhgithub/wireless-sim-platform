"""The third experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; N4): the price of the timing of the radio interface over a satellite.

One terminal, one satellite and one gateway over a ``Transparent Payload``, with the same traffic —
a 64-byte packet every slot of 1 ms, as much as one transport block a slot — under three orbits,
with the HARQ feedback on and with it switched off. Each arm is an ``ExperimentSpec`` under
``scenarios_examples/`` whose sweep is the feedback; a person runs one with a single command. What
the runs give is written in ``scenarios_examples/results/ntn_timing_harq.csv`` and held here to what
the engine makes, and the relations between the figures are held to what Release 17 says of them.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import pytest

from wsim.cli.common import load_experiment
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.scheduler.sweep import expand_sweep, scenario_for

from .test_satellite_node import compile_satellite_plan

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
ARMS = ("ntn_timing_leo_550", "ntn_timing_leo_1200", "ntn_timing_geo")
#: The seconds of virtual time over which each arm offers its traffic, and the altitude of its
#: satellite, as its document says.
WINDOW_S = {"ntn_timing_leo_550": 3.5, "ntn_timing_leo_1200": 10.0, "ntn_timing_geo": 2.4}
ALTITUDE_KM = {
    "ntn_timing_leo_550": 550.0,
    "ntn_timing_leo_1200": 1200.0,
    "ntn_timing_geo": 35786.0,
}
#: The HARQ processes of the uplink, sixteen by default (TS 38.214 clause 6.1), and the slot.
PROCESSES = 16
SLOT_S = 0.001
BITS_PER_PACKET = 64 * 8
SWEEP = (
    "node_profiles.terminal.interfaces.0.protocol_stack.params.ntn_timing."
    "feedback_disabled_processes"
)


def run_arm(arm: str, feedback_off: bool) -> tuple[Any, int]:
    """Run one variant of ``arm`` to its end and give its results and the scheduling offset its
    terminal read in the middle of its traffic."""
    spec = load_experiment(EXAMPLES / f"{arm}.json")
    variant = next(
        item for item in expand_sweep(spec) if bool(item.sweep_values[SWEEP]) is feedback_off
    )
    scenario = scenario_for(spec.scenario, variant)
    plan = compile_satellite_plan(scenario)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, variant.seed)
    middle = scenario.traffic_flows["uplink"].start_s + WINDOW_S[arm] / 2.0
    adapter.step_until(middle)
    k_offset = adapter.snapshot_views(["node:ue"])["node:ue"].extra["satellite_k_offset_slots"][
        "sat-1"
    ]
    adapter.step_until(scenario.duration_s)
    return adapter.collect_results(), k_offset


def figures_of(arm: str, results: Any, k_offset: int, feedback_off: bool) -> dict[str, str]:
    """One row of the document: what the run gave, as the document writes it."""
    metrics = results.metrics_summary
    service = results.terminal_service[0]
    active_s = service.uplink_harq_active_s
    throughput_kbit_s = (
        service.packets_delivered * BITS_PER_PACKET / active_s / 1000.0 if active_s > 0.0 else 0.0
    )
    return {
        "arm": arm,
        "altitude_km": f"{ALTITUDE_KM[arm]:g}",
        "k_offset_slots": str(k_offset),
        "feedback": "off" if feedback_off else "on",
        "offered": str(metrics.total_e2e_packets_sent),
        "on_the_air": str(metrics.total_hop_transmissions),
        "delivered": str(service.packets_delivered),
        "active_s": f"{active_s:.3f}",
        "wait_share": f"{service.uplink_harq_wait_share:.4f}",
        "throughput_kbit_s": f"{throughput_kbit_s:.1f}",
        "mean_delay_ms": f"{service.mean_delay_ms:.2f}"
        if service.mean_delay_ms is not None
        else "",
    }


def document_rows() -> list[dict[str, str]]:
    with (EXAMPLES / "results" / "ntn_timing_harq.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def measured() -> dict[tuple[str, bool], dict[str, str]]:
    """The figures of the six runs, by arm and feedback, as the engine gives them."""
    return {
        (arm, feedback_off): figures_of(arm, *run_arm(arm, feedback_off), feedback_off)
        for arm in ARMS
        for feedback_off in (False, True)
    }


def test_the_figures_of_the_third_experiment_are_what_its_document_says(measured: Any) -> None:
    assert [row for row in document_rows()] == [
        measured[(arm, off)] for arm in ARMS for off in (False, True)
    ]


def test_the_scheduling_offset_of_each_arm_is_the_round_trip_at_its_beam(measured: Any) -> None:
    """The offset is the least number of slots that covers the round trip at the reference point of
    the beam: eight at 550 km, where four legs of 550 km take 7.3 ms; the geostationary orbit needs
    five hundred."""
    assert int(measured[("ntn_timing_leo_550", False)]["k_offset_slots"]) == 8
    assert 16 < int(measured[("ntn_timing_leo_1200", False)]["k_offset_slots"]) <= 18
    assert int(measured[("ntn_timing_geo", False)]["k_offset_slots"]) == 500


def test_the_wait_is_what_sixteen_processes_leave_of_a_harq_round_trip(measured: Any) -> None:
    """With the feedback on, a terminal with a packet every slot sends sixteen transport blocks and
    then waits until the first is acknowledged: one slot for the feedback, ``K2`` for the grant and
    ``K_offset`` for the round trip. The share of the time it waits is one less sixteen over that
    round trip, and nothing when the round trip fits in sixteen slots."""
    for arm in ARMS:
        row = measured[(arm, False)]
        k_offset = int(row["k_offset_slots"])
        round_trip_slots = 1 + 1 + k_offset
        expected = max(0.0, (round_trip_slots - PROCESSES) / round_trip_slots)
        assert float(row["wait_share"]) == pytest.approx(expected, abs=0.02), (arm, row)


def test_with_the_feedback_off_nothing_waits_and_every_slot_carries_a_block(measured: Any) -> None:
    for arm in ARMS:
        row = measured[(arm, True)]
        assert float(row["wait_share"]) == 0.0
        assert float(row["throughput_kbit_s"]) == pytest.approx(
            BITS_PER_PACKET / SLOT_S / 1000.0, rel=0.03
        )


def test_the_document_of_each_arm_is_an_experiment_over_the_feedback() -> None:
    for arm in ARMS:
        spec = load_experiment(EXAMPLES / f"{arm}.json")
        assert set(spec.sweep_params) == {SWEEP}
        assert sorted(bool(value) for value in spec.sweep_params[SWEEP]) == [False, True]
        assert spec.scenario.traffic_flows["uplink"].packet_size_bytes == 64
        assert spec.scenario.traffic_flows["uplink"].model.params["rate_pps"] == 1000.0
        declared = spec.scenario.node_profiles["terminal"].interfaces[0].protocol_stack.params
        assert declared["ntn_timing"] == {}
