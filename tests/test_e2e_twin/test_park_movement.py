"""The park of 滨江科创园 with its pedestrians and vehicles on the move (seams S2 and S4).

The scene is run on the reference engine through the run executor, as a job of the gateway runs
it, and what a run leaves behind is held to what the owner asked of the park (Q24): a terminal
that drives from one station's cell into another's is served by the second, by the engine's
handover policy and from the terminal's own measurements; a run made twice with one seed gives
the same results; and the sixty seconds the park ships with end within a budget of time that was
set before the moving park was first run for that long.
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from presets_examples.venues import build_campus_binjiang_scenario
from wsim.compiler import compile_scenario
from wsim.contracts import FailureReasonCode, NodeRole, RunManifest
from wsim.contracts.enums import LoadLevel
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime.trace import CONTROL_LOG_CATEGORY, EVENT_TRACE_CATEGORY, PACKET_TRACE_CATEGORY
from wsim.scheduler.executor import RunExecutor
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.twin.replay import AggregatedRun, RunTraces, aggregate_run, read_run_traces

#: How long the suite's own run of the park lasts, in seconds of virtual time: long enough for
#: every vehicle to leave the street it started on, for the park's five stations to be heard by
#: terminals that have moved, and for the first vehicles to be handed from one station to another.
SHORT_RUN_S = 6.0

#: The most the park's sixty seconds may take on the engine at each ``Load Level``, in seconds
#: of wall time.
#:
#: The budgets were set before the park whose uplink its stations grant was first run for sixty
#: seconds, from ten seconds of each level measured the same way on this Mac: within capacity took
#: 10.9 s to 11.0 s on the engine through the run executor, at the edge 14.9 s and over it 23.9 s,
#: so sixty seconds takes about 66 s, 90 s and 145 s. Each budget is five times its figure, to
#: leave room for a host that other lines are testing on at the same time: the same measurement
#: has taken four times as long on a loaded host. The budgets before these stood at 180 s for the
#: one level the park then had, whose terminals each transmitted in a slot of their own.
SIXTY_SECONDS_BUDGET_S: dict[LoadLevel, float] = {
    LoadLevel.WITHIN_CAPACITY: 330.0,
    LoadLevel.AT_THE_EDGE: 450.0,
    LoadLevel.OVER_CAPACITY: 725.0,
}
#: Every ``Load Level`` of the park, in the order they are shipped.
LOAD_LEVELS = (LoadLevel.WITHIN_CAPACITY, LoadLevel.AT_THE_EDGE, LoadLevel.OVER_CAPACITY)

SIXTY_SECONDS_ASKED_FOR = os.environ.get("WSIM_SCALE_60S", "") == "1"
asked_for_sixty_seconds = pytest.mark.skipif(
    not SIXTY_SECONDS_ASKED_FOR,
    reason="the park's sixty seconds take a minute on the engine; WSIM_SCALE_60S=1 asks for them",
)

#: Failures that stop a packet before it is transmitted because the topology has no way for it.
#: A handover must never bring one of these on a terminal's packets.
NO_WAY_THROUGH = frozenset(
    {FailureReasonCode.NO_ROUTE, FailureReasonCode.UNREGISTERED, FailureReasonCode.NO_SLOT}
)


@dataclass(frozen=True)
class ParkRun:
    """One run of the park: its manifest, how long the engine took, and what it traced."""

    manifest: RunManifest
    wall_s: float
    traces: RunTraces


def run_park(duration_s: float, load_level: LoadLevel = LoadLevel.WITHIN_CAPACITY) -> ParkRun:
    """Run the park at ``load_level`` for ``duration_s`` of virtual time on a store of its own;
    return its manifest, how many seconds of wall time the engine took, and the traces the run
    archived."""
    scenario = build_campus_binjiang_scenario(load_level).model_copy(
        update={"duration_s": duration_s}
    )
    executor = RunExecutor()
    with tempfile.TemporaryDirectory() as scratch:
        store = SqliteArtifactStore(Path(scratch) / "store")
        plan = executor.compile(scenario, store)
        started = time.perf_counter()
        manifest = executor.execute(plan, store)
        wall_s = time.perf_counter() - started
        return ParkRun(manifest, wall_s, read_run_traces(manifest, store))


@pytest.fixture(scope="module")
def park_run() -> ParkRun:
    """The park run once for the tests that read what it traced."""
    return run_park(SHORT_RUN_S)


@pytest.fixture(scope="module")
def folded(park_run: ParkRun) -> AggregatedRun:
    """The same run as the twin folds it for its playback."""
    return aggregate_run(park_run.traces, window_ms=100)


def trace_digests(manifest: RunManifest) -> Mapping[str, str]:
    """The content digest of each trace the run archived."""
    return manifest.artifact_checksums


def test_a_run_of_the_park_made_twice_with_one_seed_gives_the_same_results() -> None:
    first = run_park(SHORT_RUN_S)
    second = run_park(SHORT_RUN_S)

    assert first.manifest.runner_state == second.manifest.runner_state
    assert first.manifest.metrics_summary == second.manifest.metrics_summary
    # Every packet record and every engine event is the same, byte for byte: the moving
    # terminals, the arrivals of their traffic, the handovers the policy decides and the engine's
    # decisions all repeat.
    traced = trace_digests(first.manifest)
    assert traced == trace_digests(second.manifest)
    # The run traced its packets, its engine events and its control log, in which the handover
    # policy's decisions are written down.
    assert {PACKET_TRACE_CATEGORY, EVENT_TRACE_CATEGORY, CONTROL_LOG_CATEGORY} <= set(traced)


@asked_for_sixty_seconds
@pytest.mark.parametrize("load_level", LOAD_LEVELS)
def test_the_park_s_sixty_seconds_end_within_their_budget(load_level: LoadLevel) -> None:
    run = run_park(60.0, load_level)

    assert run.manifest.termination_reason == "completed"
    budget = SIXTY_SECONDS_BUDGET_S[load_level]
    assert run.wall_s < budget, f"{load_level}: the park took {run.wall_s:.1f} s on the engine"
    # The whole run hands terminals over, as the owner asked of the park.
    assert [event for event in run.traces.events if event.event_kind == "handover"]


# -- the load levels and the stations' resources ----------------------------------------------


@pytest.fixture(scope="module")
def level_runs() -> dict[LoadLevel, ParkRun]:
    """The park run once at each ``Load Level`` for the tests that read its resources."""
    return {level: run_park(SHORT_RUN_S, level) for level in LOAD_LEVELS}


def utilisation_of(run: ParkRun) -> dict[str, float]:
    """The ``Resource Utilisation`` of each station of a run, by station."""
    folded = aggregate_run(run.traces, window_ms=100)
    return {
        station.node_id: station.resource_utilisation
        for station in folded.resources()
        if station.node_id.startswith("bs-")
    }


def test_the_three_load_levels_are_granted_three_different_shares_of_their_blocks(
    level_runs: dict[LoadLevel, ParkRun],
) -> None:
    """Within capacity every station is granted less than a quarter of its blocks; at the edge the
    busiest station is granted nearly all of its blocks while the others are granted half or
    fewer; over it every station is granted nearly all of them. So the three levels read as three
    different utilisations, and the one within capacity, which is the default, leaves room to
    spare."""
    busiest = {level: max(utilisation_of(run).values()) for level, run in level_runs.items()}

    assert busiest[LoadLevel.WITHIN_CAPACITY] < busiest[LoadLevel.AT_THE_EDGE]
    assert busiest[LoadLevel.AT_THE_EDGE] <= busiest[LoadLevel.OVER_CAPACITY]
    within = utilisation_of(level_runs[LoadLevel.WITHIN_CAPACITY])
    edge = utilisation_of(level_runs[LoadLevel.AT_THE_EDGE])
    over = utilisation_of(level_runs[LoadLevel.OVER_CAPACITY])
    assert len(within) == len(edge) == len(over) == 5
    assert max(within.values()) < 0.25
    assert busiest[LoadLevel.AT_THE_EDGE] > 0.8
    assert min(edge.values()) < 0.75
    assert min(over.values()) > 0.9
    # A scenario of the park states the level it was built for.
    for level, run in level_runs.items():
        flows = run.traces.scenario.traffic_flows if run.traces.scenario is not None else {}
        assert run.traces.scenario is not None and run.traces.scenario.load_level is level
        assert flows


def test_every_station_of_the_park_has_a_resource_utilisation_and_a_carrying_efficiency(
    level_runs: dict[LoadLevel, ParkRun],
) -> None:
    """Each station's utilisation is its blocks granted over its blocks available, and its carrying
    efficiency the uplink its terminals sent it that it handed on to the core, over the blocks it
    granted: a number no greater than the bytes of a packet over the blocks of its grant, since a
    grant carries one packet."""
    packet_bytes = 64
    blocks_per_grant = 8
    for run in level_runs.values():
        for station in aggregate_run(run.traces, window_ms=100).resources():
            if not station.node_id.startswith("bs-"):
                continue
            assert station.prb_available > 0
            assert station.resource_utilisation == pytest.approx(
                station.prb_granted / station.prb_available
            )
            assert station.carrying_efficiency_bytes_per_prb is not None
            assert (
                0.0 < station.carrying_efficiency_bytes_per_prb <= packet_bytes / blocks_per_grant
            )
            assert station.carrying_efficiency_bytes_per_prb == pytest.approx(
                station.payload_delivered_bytes / station.prb_granted
            )


# -- the handover ----------------------------------------------------------------------------


def test_a_run_of_the_park_hands_terminals_over(park_run: ParkRun, folded: AggregatedRun) -> None:
    """The park's run has handovers: the engine traced a ``Cell Handover`` for at least one
    terminal, and the twin's folding of the run counts the same number."""
    traced = [event for event in park_run.traces.events if event.event_kind == "handover"]

    assert traced, "no terminal of the park was handed over"
    assert len(folded.handovers) == len(traced)
    # Each handover falls in one window of the playback, so the windows count them all together.
    assert sum(len(folded.frame(index).handovers) for index in range(folded.frame_count)) == len(
        traced
    )


def test_a_mover_that_drives_from_one_station_s_cell_into_another_s_is_served_by_the_policy(
    park_run: ParkRun, folded: AggregatedRun
) -> None:
    """A vehicle that leaves the cell of the station it started with is served by the station it
    drives into. The policy decides it from what the vehicle measures of the two stations: its
    decision is in the run's control log, and the engine records the change as a ``Cell
    Handover``. The vehicle's packets reach the station that serves it, before the handover and
    after it, and are delivered to the park's core through either: none of them is stopped for
    want of a route."""
    traces = park_run.traces
    first = next(event for event in traces.events if event.event_kind == "handover")
    mover = first.target_id.removeprefix("node:")
    previous, target = first.payload["previous_station_id"], first.payload["target_station_id"]
    handed_at_s = first.sim_time_s

    # The policy's own decision, taken before the engine applied it: it wrote the vehicle's next
    # hop over the station it measured to be better.
    decisions = [
        entry
        for entry in traces.replay
        if any(action.target_id == first.target_id for action in entry.actions)
    ]
    assert decisions and decisions[0].sim_time_s <= handed_at_s
    next_hops = [
        write["next_hop_node_id"]
        for entry in decisions
        for action in entry.actions
        for knob, write in action.knob_writes.items()
        if action.target_id == first.target_id and knob == "routing.next_hop"
    ]
    assert next_hops[0] == target
    assert first.payload["reason"].startswith("event A3: neighbour")

    # What the vehicle sent: to the station it started with, then to the one it was handed to. A
    # packet is recorded at the end of its airtime, and one on the air when the handover took
    # effect lands at either station, so the first 200 ms after it are left out of both counts.
    sent = [
        record
        for record in traces.records
        if record.lineage.flow_id == f"{mover}-up" and record.src_node_id == mover
    ]
    before = [record for record in sent if record.sim_time_s < handed_at_s]
    after = [record for record in sent if record.sim_time_s > handed_at_s + 0.2]
    assert {record.dst_node_id for record in before if record.delivered_hop} == {previous}
    assert {record.dst_node_id for record in after if record.delivered_hop} == {target}
    assert before and after
    # No packet of the vehicle was stopped for want of a way to the core, and the ones it sent
    # after the handover were delivered end to end, by the station that serves it now.
    assert not [record for record in sent if record.failure_reason in NO_WAY_THROUGH]
    delivered_after = [
        record
        for record in traces.records
        if record.lineage.flow_id == f"{mover}-up"
        and record.delivered_e2e
        and record.sim_time_s > handed_at_s + 0.2
    ]
    assert delivered_after
    assert {record.src_node_id for record in delivered_after} == {target}

    # The twin's playback shows the vehicle with one station and then with the other.
    window = int(handed_at_s // folded.window_s)
    assert folded.serving[window - 1][mover] == previous
    assert folded.serving[window + 1][mover] == target


# -- what the scene is made of ---------------------------------------------------------------


def test_the_park_s_interference_coupling_is_not_pruned_by_its_logical_links() -> None:
    """A terminal of the park is linked to every station it may be handed to — a mover to all
    five, a camera to the one nearest it — and is coupled by interference with every station it
    hears, as ADR-0004 requires: the coupling is built from the band and the received power alone
    and never from the links. A mover is coupled with every station of the park, and a camera,
    which is linked to one, with more than that one."""
    scenario = build_campus_binjiang_scenario()
    plan = compile_scenario(
        scenario, reference_capability_manifest(), plugins=official_plugins().manifests
    )
    engine = ReferenceDiscreteEventAdapter()
    engine.prepare(plan, {}, scenario.base_seed)
    engine.step_until(0.0)

    stations = sorted(
        node_id
        for node_id, node in scenario.nodes.items()
        if scenario.node_profiles[node.profile_id].role is NodeRole.RELAY
    )
    station_interfaces = {f"iface:{node_id}:rf0" for node_id in stations}
    coupled_into: dict[str, set[str]] = {}
    for edge in engine.coupling_edges():
        if edge.dst_id in station_interfaces:
            coupled_into.setdefault(edge.src_id, set()).add(edge.dst_id)
    for node_id, node in scenario.nodes.items():
        if scenario.node_profiles[node.profile_id].role is not NodeRole.TERMINAL:
            continue
        uplinks = sorted(
            link.link_id for link in scenario.logical_links.values() if link.src_node_id == node_id
        )
        heard = coupled_into.get(f"iface:{node_id}:rf0", set())
        if node.metadata["terminal_type"] == "fixed_camera":
            assert len(uplinks) == 1, node_id
            assert len(heard) > 1, node_id
        else:
            assert len(uplinks) == len(stations), node_id
            # Coupled with every station of the park, whichever of them it is linked to.
            assert heard == station_interfaces, node_id
