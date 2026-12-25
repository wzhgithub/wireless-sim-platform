"""The invariants the new primitives keep (seams S1 and S2).

Every primitive the Digital Twin adds to the reference engine leaves its rules standing: a packet
is lost only by the Unified Per-Packet Adjudication Chain or before it is sent, interference is
never decided by the ``Logical Link`` graph (ADR-0004), the channel authority stays exclusive
(ADR-0006), and the same run gives the same bytes (ADR-0005, ADR-0008).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    MAC_FAILURES,
    PHY_FAILURES,
    ScenarioBuilder,
    assert_every_failure_is_classified,
    node_target,
    trace_asset,
)

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    FailureReasonCode,
    NodeRole,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.store import SqliteArtifactStore

from .support import (
    SHORT_PACKET_BYTES,
    access_profile,
    compile_plan,
    drive,
    events_of,
    handover_a3_binding,
    knob_commit,
    prepared,
    registry,
    store_plan,
    two_cell_scenario,
)

SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}


def everything_scenario(*, base_seed: int = 42) -> Any:
    """One run that uses every primitive the Digital Twin adds.

    A terminal drives a closed route through fast fading and is handed over between two stations
    that schedule their downlink in ``Physical Resource Blocks``; a pair on the same band talks
    CSMA beside them.
    """
    builder = ScenarioBuilder("everything", duration_s=4.0)
    builder.with_propagation("prop.doppler_fast_fading.v1")
    builder.with_profiles(
        access_profile(
            "station",
            NodeRole.RELAY,
            stack="mac.prb_ofdma.v1",
            stack_params={"total_prbs": 20, "scheduler": "rr"},
            tx_power_dbm=30.0,
        ),
        access_profile("core", NodeRole.GATEWAY),
        access_profile(
            "shuttle",
            NodeRole.TERMINAL,
            tx_power_dbm=24.0,
            mobility="mob.waypoints.v1",
            mobility_params={
                "waypoints_m": [[0.0, 0.0, 0.0], [120.0, 0.0, 0.0]],
                "speed_mps": 40.0,
                "closed_loop": True,
            },
            stack_params=SLOT,
        ),
        access_profile("talker", stack="mac.csma.v1", stack_params={"contention_window_slots": 7}),
    )
    builder.with_node("bs1", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("bs2", "station", position=(200.0, 0.0, 20.0))
    builder.with_node("g0", "core", position=(100.0, 200.0, 20.0))
    builder.with_node("ue", "shuttle", position=(40.0, 0.0, 1.5))
    builder.with_node("x", "talker", position=(100.0, 80.0, 1.5))
    builder.with_node("y", "talker", position=(160.0, 80.0, 1.5))
    builder.with_link("ue", "rf0", "bs1", "rf0", link_id="ue-bs1")
    builder.with_link("ue", "rf0", "bs2", "rf0", link_id="ue-bs2")
    builder.with_link("bs1", "rf0", "g0", "rf0", link_id="bs1-g0")
    builder.with_link("bs2", "rf0", "g0", "rf0", link_id="bs2-g0")
    builder.with_link("g0", "rf0", "bs1", "rf0", link_id="g0-bs1")
    builder.with_link("bs1", "rf0", "ue", "rf0", link_id="bs1-ue")
    builder.with_link("bs2", "rf0", "ue", "rf0", link_id="bs2-ue")
    builder.with_link("x", "rf0", "y", "rf0")
    builder.with_flow("up", "ue", "g0", rate_pps=60.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_flow("down", "g0", "ue", rate_pps=300.0, packet_size_bytes=16, mcs=1)
    builder.with_flow("talk", "x", "y", rate_pps=200.0, packet_size_bytes=32, mcs=1)
    binding = handover_a3_binding()
    builder.plugin_bindings[binding.instance_id] = binding
    return builder.build(base_seed=base_seed)


def with_handover(spec: Any) -> ReferenceDiscreteEventAdapter:
    return prepared(spec, plugins=registry(handover_a3_manifest()))


def test_a_packet_is_lost_only_by_the_adjudication_chain_or_before_it_is_sent() -> None:
    adapter = with_handover(everything_scenario())

    drive(adapter, 4.0)

    output = adapter.collect_results()
    records = output.packet_records
    assert len(records) > 400
    assert_every_failure_is_classified(records, output.metrics_summary)
    # A packet that went on the air and was lost carries the PHY's verdict, and what the chain saw.
    on_the_air = [record for record in records if record.rx_power_dbm is not None]
    assert on_the_air
    assert all(
        record.delivered_hop or record.failure_reason in PHY_FAILURES for record in on_the_air
    )
    assert all(record.failure_reason not in MAC_FAILURES for record in on_the_air)
    # A packet never gets more attempts than its MAC allows; one that is given up ends as a record.
    attempts: dict[str, int] = defaultdict(int)
    for record in records:
        attempts[record.lineage.transmission_id] = max(
            attempts[record.lineage.transmission_id], record.lineage.attempt_id
        )
    assert max(attempts.values()) <= 4


def test_a_co_channel_talker_no_logical_link_joins_to_the_victim_still_interferes() -> None:
    def victim_readings(
        *, talker_silenced_at: float | None = None
    ) -> tuple[
        list[tuple[float, float | None, float | None]], set[tuple[str, str]], set[tuple[str, str]]
    ]:
        """The victim's receptions, and the couplings into its receiver before and after."""
        builder = ScenarioBuilder("coupling", duration_s=0.6)
        builder.with_propagation("prop.doppler_fast_fading.v1")
        builder.with_profiles(
            access_profile("victim", stack="mac.prb_ofdma.v1", stack_params={"total_prbs": 20}),
            access_profile("listener"),
            # A talker in the victim's own transmit slot, so that both are on the air together.
            access_profile(
                "talker",
                tx_power_dbm=26.0,
                stack_params={"frame_duration_s": 0.002, "slots_per_frame": 2, "tx_slots": [0]},
            ),
        )
        builder.with_node("a", "victim", position=(0.0, 0.0, 1.5))
        builder.with_node("b", "listener", position=(60.0, 0.0, 1.5))
        builder.with_node("x", "talker", position=(30.0, 40.0, 1.5))
        builder.with_node("y", "listener", position=(90.0, 40.0, 1.5))
        builder.with_link("a", "rf0", "b", "rf0")
        builder.with_link("x", "rf0", "y", "rf0")  # joined to its own listener and to nobody else
        builder.with_flow("victim", "a", "b", rate_pps=800.0, packet_size_bytes=16, mcs=1)
        builder.with_flow("talk", "x", "y", rate_pps=1000.0, packet_size_bytes=16, mcs=1)
        adapter = prepared(builder.build())
        drive(adapter, 0.2)
        edges_before = {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}
        if talker_silenced_at is not None:
            adapter.apply_knob_commit(
                knob_commit(node_target("x"), "node.enabled", False, apply_at_s=talker_silenced_at)
            )
            drive(adapter, 0.4)
            edges_after = {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}
        else:
            edges_after = edges_before
        return (
            [
                (record.sim_time_s, record.interference_dbm, record.effective_sinr_db)
                for record in adapter.collect_results().packet_records
                if record.src_node_id == "a"
            ],
            edges_before,
            edges_after,
        )

    readings, edges_before, edges_after = victim_readings(talker_silenced_at=0.3)

    # The talker's Radio Interface is coupled into the victim's receiver although no Logical Link
    # joins them, and its power is in the interference of the victim's receptions.
    assert ("iface:x:rf0", "iface:b:rf0") in edges_before
    before = [item for item in readings if item[0] < 0.29]
    after = [item for item in readings if item[0] > 0.31]
    jammed = [item for item in before if item[1] is not None]
    clear = [item for item in before if item[1] is None]
    assert len(jammed) > len(before) // 4 and len(clear) > len(before) // 4
    # The talker's 26 dBm costs the victim most of its signal-to-noise ratio.
    assert all(item[2] is not None and item[2] < 10.0 for item in jammed)
    assert all(item[2] is not None and item[2] > 20.0 for item in clear)
    # Once the talker's node is switched off its coupling is gone and so is its interference.
    assert ("iface:x:rf0", "iface:b:rf0") not in edges_after
    assert after and all(item[1] is None for item in after)
    assert all(item[2] is not None and item[2] > 20.0 for item in after)


def driven_by_the_handover_policy(spec: Any, until_s: float) -> ReferenceDiscreteEventAdapter:
    """Run ``spec`` on the reference engine under the A3 handover policy, as the runner would."""
    from wsim.runtime.runner import advance

    manifest = handover_a3_manifest()
    plugins = registry(manifest)
    plan = compile_plan(spec, plugins=plugins)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, plan.expanded_scenario.base_seed)
    bridge = TickBatchedControlBridge(
        plan, plugins, plugins={(manifest.plugin_id, manifest.version): HandoverA3Policy()}
    )
    advance(adapter, until_s, bridge, should_stop=lambda: None)
    bridge.close()
    return adapter


def test_a_handover_moves_traffic_and_leaves_the_interference_coupling_alone() -> None:
    handed = driven_by_the_handover_policy(everything_scenario(), 4.0)
    unhanded = with_handover(everything_scenario())
    drive(unhanded, 4.0)

    handovers = handed.handovers()
    assert handovers  # the terminal was handed over
    routing = [
        event
        for event in events_of(handed.collect_trace_events(), "knob_commit_applied")
        if event.payload["knob_id"] == "routing.next_hop"
    ]
    assert len(routing) == len(handovers)

    # ``routing.next_hop`` dirties the Logical Link graph only. The couplings were recomputed as
    # often with the handovers as without them: on the periodic refresh and not once more.
    def refreshes(adapter: ReferenceDiscreteEventAdapter) -> int:
        return len(events_of(adapter.collect_trace_events(), "interference_graph_recomputed"))

    assert refreshes(handed) > 10
    assert refreshes(handed) == refreshes(unhanded)
    knob = next(
        item for item in reference_capability_manifest().knobs if item.knob_id == "routing.next_hop"
    )
    assert [graph.value for graph in knob.dirty_graphs] == ["logical_graph"]


def test_the_channel_authority_stays_exclusive_under_the_new_propagation_model() -> None:
    """A traced loss must be the only loss authority on its link (ADR-0006): the fading model is a
    synthetic one, so a receiver cannot take its loss from a trace beside it."""
    builder = ScenarioBuilder("authority", duration_s=0.2)
    builder.with_propagation("prop.doppler_fast_fading.v1")
    builder.with_profiles(
        access_profile("measured", channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE)
    )
    builder.with_node("a", "measured", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "measured", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_trace_binding(trace_asset(), ("a", "b"))

    asset = trace_asset()
    with pytest.raises(ChannelAuthorityConflictError, match="passthrough"):
        compile_scenario(
            builder.build(),
            reference_capability_manifest(),
            assets={(asset.asset_id, asset.version): asset},
        )


def test_the_same_run_gives_the_same_bytes_whatever_primitives_it_uses(
    store: SqliteArtifactStore, tmp_path: Any
) -> None:
    del tmp_path
    plugins = registry(handover_a3_manifest())
    plan = store_plan(compile_plan(everything_scenario(), plugins=plugins), store)

    def run_once() -> Any:
        hook = TickBatchedControlBridge(
            plan, plugins, plugins={(handover_a3_manifest().plugin_id, "1.0.0"): HandoverA3Policy()}
        )
        return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook)

    first = run_once()
    second = run_once()

    assert second == first
    assert first.artifact_checksums["packet_trace"] == second.artifact_checksums["packet_trace"]
    assert set(first.artifact_checksums) == {"packet_trace", "event_trace", "control_replay_log"}


def test_another_seed_gives_another_run_under_fading(store: SqliteArtifactStore) -> None:
    plugins = registry(handover_a3_manifest())

    def run_once(seed: int) -> str:
        plan = store_plan(compile_plan(everything_scenario(base_seed=seed), plugins=plugins), store)
        hook = TickBatchedControlBridge(
            plan, plugins, plugins={("plugins_examples.handover_a3", "1.0.0"): HandoverA3Policy()}
        )
        return run_simulation(
            plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook
        ).artifact_checksums["packet_trace"]

    assert run_once(42) != run_once(43)


def test_a_grant_that_is_lost_is_sent_again_by_the_chain_s_rules_not_dropped_by_the_scheduler() -> (
    None
):
    adapter = prepared(two_cell_scenario(policy=False, speed_mps=0.0))

    drive(adapter, 2.0)

    records = adapter.collect_results().packet_records
    assert records
    # Every grant ended in a record with a verdict of one of the two kinds there are.
    assert all(
        record.delivered_hop or record.failure_reason in MAC_FAILURES | PHY_FAILURES
        for record in records
    )
    assert not [record for record in records if record.failure_reason is FailureReasonCode.NO_SLOT]
