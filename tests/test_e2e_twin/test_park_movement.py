"""The park of 滨江科创园 with its pedestrians and vehicles on the move (seams S2 and S4).

The scene is run on the reference engine through the run executor, as a job of the gateway runs
it, and what a run leaves behind is held to what the owner asked of the park (Q24): a run made
twice with one seed gives the same results, and the sixty seconds the park ships with end within
a budget of time that was set before the moving park was first run for that long.
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from presets_examples.venues import build_campus_binjiang_scenario
from wsim.compiler import compile_scenario
from wsim.contracts import RunManifest
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.scheduler.executor import RunExecutor
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore

#: How long the suite's own run of the park lasts, in seconds of virtual time: long enough for
#: every vehicle to leave the street it started on and for the park's five stations to be heard
#: by terminals that have moved.
SHORT_RUN_S = 3.0

#: The most the park's sixty seconds may take on the engine, in seconds of wall time.
#:
#: The budget was set before the moving park was first run for sixty seconds, from the park as it
#: stood at commit 7573c31, whose pedestrians stood still: on this Mac, ten seconds of it took
#: 5.7 s to 6.0 s on the engine through the run executor, so sixty took about 36 s. Ten seconds
#: of the moving park took 6.5 s to 6.7 s measured the same way. The budget is five times the
#: standing park's figure, to leave room for a host that other lines are testing on at the same
#: time: the same measurement has taken four times as long on a loaded host.
SIXTY_SECONDS_BUDGET_S = 180.0

SIXTY_SECONDS_ASKED_FOR = os.environ.get("WSIM_SCALE_60S", "") == "1"
asked_for_sixty_seconds = pytest.mark.skipif(
    not SIXTY_SECONDS_ASKED_FOR,
    reason="the park's sixty seconds take a minute on the engine; WSIM_SCALE_60S=1 asks for them",
)


def run_park(duration_s: float) -> tuple[RunManifest, float]:
    """Run the park for ``duration_s`` of virtual time on a store of its own; return its manifest
    and how many seconds of wall time the engine took."""
    scenario = build_campus_binjiang_scenario().model_copy(update={"duration_s": duration_s})
    executor = RunExecutor()
    with tempfile.TemporaryDirectory() as scratch:
        store = SqliteArtifactStore(Path(scratch) / "store")
        plan = executor.compile(scenario, store)
        started = time.perf_counter()
        manifest = executor.execute(plan, store)
        return manifest, time.perf_counter() - started


def trace_digests(manifest: RunManifest) -> Mapping[str, str]:
    """The content digest of each trace the run archived."""
    return manifest.artifact_checksums


def test_a_run_of_the_park_made_twice_with_one_seed_gives_the_same_results() -> None:
    first, _ = run_park(SHORT_RUN_S)
    second, _ = run_park(SHORT_RUN_S)

    assert first.runner_state == second.runner_state
    assert first.metrics_summary == second.metrics_summary
    # Every packet record and every engine event is the same, byte for byte: the moving
    # terminals, the arrivals of their traffic and the engine's decisions all repeat.
    assert trace_digests(first) == trace_digests(second)
    assert "packet_trace" in trace_digests(first) and "event_trace" in trace_digests(first)


@asked_for_sixty_seconds
def test_the_park_sixty_seconds_end_within_their_budget() -> None:
    manifest, wall_s = run_park(60.0)

    assert manifest.termination_reason == "completed"
    assert wall_s < SIXTY_SECONDS_BUDGET_S, f"the park took {wall_s:.1f} s on the engine"


def test_the_park_s_interference_coupling_is_not_pruned_by_its_logical_links() -> None:
    """Each terminal of the park has one ``Logical Link``, to the station it sends to, and is
    coupled by interference with every station it hears, as ADR-0004 requires: the coupling is
    built from the band and the received power alone and never from the links. A handover policy
    that one day moves a terminal to another station will find that station's coupling there
    already."""
    scenario = build_campus_binjiang_scenario()
    plan = compile_scenario(
        scenario, reference_capability_manifest(), plugins=official_plugins().manifests
    )
    engine = ReferenceDiscreteEventAdapter()
    engine.prepare(plan, {}, scenario.base_seed)
    engine.step_until(0.0)

    stations = sorted(node_id for node_id in scenario.nodes if node_id.startswith("bs-"))
    station_interfaces = {f"iface:{node_id}:rf0" for node_id in stations}
    coupled_into: dict[str, set[str]] = {}
    for edge in engine.coupling_edges():
        if edge.dst_id in station_interfaces:
            coupled_into.setdefault(edge.src_id, set()).add(edge.dst_id)
    assert len(scenario.logical_links) == 200
    for node_id in scenario.nodes:
        if node_id in stations:
            continue
        assert sum(link.src_node_id == node_id for link in scenario.logical_links.values()) == 1, (
            node_id
        )
        # Coupled with more stations than the one it is linked to.
        assert len(coupled_into[f"iface:{node_id}:rf0"]) > 1, node_id
