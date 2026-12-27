"""A scenario on the ground gives the results it gave before the satellite line touched the engine.

The adjudication of a packet learned the delay of propagation, the arrival of a signal and the
channel of TR 38.811 for scenarios that name a ``Constellation`` (ADR-0015, "Delay and Doppler").
A scenario that names none keeps the engine's present behaviour: the same metrics, the same packet
records and the same engine events, byte for byte. Each digest below was computed from the run as
it stood before that work; it is the digest of the canonical JSON of the metrics summary, every
packet record and every engine event with its payload, and it holds the whole result at once.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from test_engine_and_golden_phy.support import (
    co_channel_scenario,
    heterogeneous_64_scenario,
    interface_target,
    knob_commit,
    node_target,
    single_link_scenario,
)
from test_engine_ref_twin.support import prepared, two_cell_scenario

from wsim.contracts import ScenarioSpec, sha256_canonical
from wsim.engine_ref import ReferenceDiscreteEventAdapter


def digest_of(adapter: ReferenceDiscreteEventAdapter) -> str:
    """The digest of everything a run produced: its metrics, its records and its events."""
    output = adapter.collect_results()
    return sha256_canonical(
        {
            "metrics": output.metrics_summary.model_dump(mode="json"),
            "records": [record.model_dump(mode="json") for record in output.packet_records],
            "events": [
                [event.sim_time_s, event.event_kind, event.target_id, event.payload]
                for event in adapter.collect_trace_events()
            ],
        }
    )


def terrestrial_runs() -> dict[str, Callable[[], ReferenceDiscreteEventAdapter]]:
    """One run of each family of scenario the engine had before satellites, each run to its end."""

    def finished(spec: ScenarioSpec) -> ReferenceDiscreteEventAdapter:
        adapter = prepared(spec)
        adapter.step_until(spec.duration_s)
        return adapter

    def knobby() -> ReferenceDiscreteEventAdapter:
        """The single link under Control Knob commits of every boundary: at the next transmission,
        at the next frame, and at once."""
        adapter = prepared(single_link_scenario(duration_s=2.0))
        for commit in (
            knob_commit(interface_target("a"), "radio.tx_power_dbm", 24.0, apply_at_s=0.05),
            knob_commit(interface_target("a"), "radio.mcs", 1, apply_at_s=0.3),
            knob_commit(interface_target("b"), "radio.center_freq_hz", 2.401e9, apply_at_s=0.7),
            knob_commit(
                interface_target("a"),
                "tdma.slot_table",
                {"frame_duration_s": 0.02, "slots_per_frame": 4, "tx_slots": [1, 3]},
                apply_at_s=1.0,
            ),
            knob_commit(node_target("b"), "node.enabled", False, apply_at_s=1.2),
            knob_commit(node_target("b"), "node.enabled", True, apply_at_s=1.5),
        ):
            adapter.apply_knob_commit(commit)
        adapter.step_until(2.0)
        return adapter

    return {
        "single-link-tdma": lambda: finished(single_link_scenario()),
        "single-link-csma": lambda: finished(single_link_scenario(stack="mac.csma.v1")),
        "heterogeneous-64": lambda: finished(heterogeneous_64_scenario()),
        "co-channel": lambda: finished(
            co_channel_scenario(with_interferer=True, with_jammer=True, with_weak_interferer=True)
        ),
        "two-cell-handover": lambda: finished(two_cell_scenario(policy=False)),
        "knobby-link": knobby,
    }


#: The digest of each run above, as it stood before the satellite line touched the adjudication.
DIGESTS: dict[str, str] = {
    "co-channel": "704231216b210b7dd8d7ba4cc50b87aebb6aefcece0533c189c20b0556a52dab",
    "heterogeneous-64": "003a6c0568b335c476569fa7c4f08d615f04583f3da07f091607662c25cceb1e",
    "knobby-link": "35579cfaab3345f6dd392d9cba4d79196efdbaedf9c5b9a8852dc00eca77f7f4",
    "single-link-csma": "0eb38c654c4f83303ed54fe43da08a258e6e04086a69a3fddbd1e8744212ed44",
    "single-link-tdma": "c627ebdce1aee71826b6baeddf49008cebc3f5ea779931bb75132d3d7f33bb19",
    "two-cell-handover": "681f2b7676cf787f110da9f8e9bc854c9938afd548b7c9a35b0b54805a2763c5",
}


@pytest.mark.parametrize("name", sorted(terrestrial_runs()))
def test_a_scenario_on_the_ground_keeps_the_result_it_had(name: str) -> None:
    adapter = terrestrial_runs()[name]()

    assert digest_of(adapter) == DIGESTS[name]


def test_a_scenario_on_the_ground_traces_no_arrival_of_a_signal() -> None:
    """The arrival of a signal is an event of a scenario with a ``Constellation``; on the ground a
    transmission still ends where it began, at the end of its airtime, and nothing else is
    traced."""
    adapter = terrestrial_runs()["single-link-tdma"]()
    kinds = {event.event_kind for event in adapter.collect_trace_events()}

    assert "rx_begin" not in kinds
    assert "rx_end" not in kinds
