"""Control Knob commits on the reference engine: ``Δt``, ``apply_boundary`` and ``dirty_graphs``."""

from __future__ import annotations

import math
from typing import Any

import pytest

from wsim.contracts import (
    ApplyBoundary,
    CapabilityMismatchError,
    DirtyGraphKind,
    FailureReasonCode,
    PacketEventRecord,
    ResourceNotFoundError,
    RunnerState,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import SimulationRunner
from wsim.store import SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    ScriptedHook,
    assert_close,
    compile_plan,
    db_to_linear,
    interface_target,
    jammer_profile,
    knob_commit,
    log_distance_path_loss_db,
    noise_dbm,
    read_events,
    read_trace,
    run,
    store_plan,
    terminal_profile,
    value_of,
)

SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
AIRTIME_S = 24 * 8 / 1e6 + 512 * 8 / 4e6
NOISE_DBM = noise_dbm(20e6)
HOPPED_HZ = 2.43e9  # [2.42, 2.44] GHz: clear of the jammer's [2.39, 2.41] GHz


def jammed_link(*, jammer_hz: float = 2.4e9) -> tuple[ScenarioBuilder, Any]:
    """``a -> b`` on the access band under a barrage jammer that shares exactly that band."""
    builder = ScenarioBuilder("knob-commits", duration_s=0.6).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
        jammer_profile(band=(jammer_hz, 20e6)),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=10.0)
    builder.with_node("j", "jammer", "red", position=(60.0, 80.0, 10.0))
    builder.with_jammer("barrage", "j")
    return builder, None


def clean_sinr_db(frequency_hz: float) -> float:
    """SINR of the unjammed 60 m link at ``frequency_hz``."""
    return 20.0 - log_distance_path_loss_db(60.0, frequency_hz, exponent=3.0) - NOISE_DBM


def events_of(manifest: Any, store: SqliteArtifactStore, kind: str) -> list[Any]:
    return [event for event in read_events(manifest, store) if event.event_kind == kind]


def link_records(manifest: Any, store: SqliteArtifactStore) -> list[PacketEventRecord]:
    return [record for record in read_trace(manifest, store) if record.src_node_id == "a"]


def test_a_delayed_frequency_hop_waits_for_the_tx_boundary_and_hops_off_the_jammed_band(
    store: SqliteArtifactStore,
) -> None:
    """``radio.center_freq_hz``: ``NEXT_TX_BOUNDARY`` with ``INTERFERENCE_GRAPH`` dirty."""
    builder, _ = jammed_link()
    plan = store_plan(compile_plan(builder.build()), store)
    hop = 0.0505  # Δt: the commit falls due while the packet of the 0.35 s slot is on the air
    hook = ScriptedHook(
        plan={
            0.3: [
                knob_commit(
                    interface_target("a"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.3
                ),
                knob_commit(
                    interface_target("b"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.3
                ),
            ]
        },
        decision_delay_s=hop,
    )

    manifest = run(plan, store, control_hook=hook)

    # The hook decided at 0.3 s; the commits fell due at 0.3505 s ...
    assert hook.decision_times == [0.3]
    scheduled = events_of(manifest, store, "knob_commit_scheduled")
    assert {event.sim_time_s for event in scheduled} == {0.3}
    assert {event.payload["apply_at_s"] for event in scheduled} == {0.3 + hop}
    assert {tuple(event.payload["dirty_graphs"]) for event in scheduled} == {
        ("interference_graph",)
    }
    # ... but a and b were mid-transmission, so the value was written when they went idle.
    applied = events_of(manifest, store, "knob_commit_applied")
    assert len(applied) == 2
    assert all(event.sim_time_s == pytest.approx(0.35 + AIRTIME_S) for event in applied)
    assert {event.target_id for event in applied} == {"iface:a:rf0", "iface:b:rf0"}

    records = link_records(manifest, store)
    in_flight = [record for record in records if abs(record.sim_time_s - (0.35 + AIRTIME_S)) < 1e-9]
    # The packet on the air when the commit fell due was not torn: it was received, whole, on
    # the old (jammed) frequency.
    assert len(in_flight) == 1
    assert in_flight[0].failure_reason is FailureReasonCode.JAMMING_DOMINANT
    # ... at exactly the received power of the old frequency, not of the new one.
    assert_close(
        value_of(in_flight[0], "rx_power_dbm"),
        20.0 - log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0),
    )
    assert clean_sinr_db(HOPPED_HZ) < clean_sinr_db(2.4e9)  # the new value would differ
    # Every later packet is sent on the new frequency, which the jammer does not cover.
    later = [record for record in records if record.sim_time_s > 0.35 + AIRTIME_S]
    assert later and all(
        record.delivered_hop and record.interference_dbm is None for record in later
    )
    for record in later:
        assert_close(value_of(record, "effective_sinr_db"), clean_sinr_db(HOPPED_HZ))
    earlier = [record for record in records if record.sim_time_s < 0.35]
    assert earlier and all(
        record.failure_reason is FailureReasonCode.JAMMING_DOMINANT for record in earlier
    )


def test_the_hop_recomputes_only_the_coupling_pairs_around_the_two_hopped_interfaces(
    store: SqliteArtifactStore,
) -> None:
    builder, _ = jammed_link()
    plan = store_plan(compile_plan(builder.build()), store)
    hook = ScriptedHook(
        plan={
            0.3: [
                knob_commit(
                    interface_target("a"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.3
                ),
                knob_commit(
                    interface_target("b"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.3
                ),
            ]
        }
    )

    manifest = run(plan, store, control_hook=hook)

    recomputed = events_of(manifest, store, "interference_graph_recomputed")
    # One full build, then one incremental refresh per committed knob (a, then b).
    assert [event.payload["scope"] for event in recomputed] == ["all", "interfaces", "interfaces"]
    initial = recomputed[0]
    incremental = recomputed[1:]
    # Initial graph: the jammer couples into a and b.
    assert ("iface:j:rf0", "iface:b:rf0") in {tuple(pair) for pair in initial.payload["added"]}
    # Incremental: only the pairs around the hopped interface were evaluated, not all of them.
    assert [event.payload["interfaces"] for event in incremental] == [
        ["iface:a:rf0"],
        ["iface:b:rf0"],
    ]
    assert all(
        event.payload["pairs_evaluated"] == 2 * 3 - 1 < initial.payload["pairs_evaluated"]
        for event in incremental
    )
    removed = {tuple(pair) for event in incremental for pair in event.payload["removed"]}
    assert ("iface:j:rf0", "iface:b:rf0") in removed
    assert ("iface:j:rf0", "iface:a:rf0") in removed
    # a and b hop one after the other: their mutual coupling briefly disappears and returns.
    added = {tuple(pair) for event in incremental for pair in event.payload["added"]}
    assert added == {("iface:a:rf0", "iface:b:rf0")}
    assert (
        incremental[-1].payload["edge_count"]
        == initial.payload["edge_count"] - len(removed) + len(added)
        == 1
    )


def test_an_immediate_jammer_toggle_splits_the_packet_in_flight_into_two_chunks(
    store: SqliteArtifactStore,
) -> None:
    """``jammer.enabled``: ``IMMEDIATE_WITH_CHUNK_SPLIT``; Δt puts it due mid-transmission."""
    builder, _ = jammed_link()
    plan = store_plan(compile_plan(builder.build()), store)
    toggle = knob_commit(interface_target("j"), "jammer.enabled", False, apply_at_s=0.1)
    assert toggle.apply_boundary is ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT
    hook = ScriptedHook(plan={0.1: [toggle]}, decision_delay_s=0.0505)

    manifest = run(plan, store, control_hook=hook)

    applied = events_of(manifest, store, "knob_commit_applied")
    assert [event.sim_time_s for event in applied] == [pytest.approx(0.1505)]  # no boundary wait
    adjudicated = [
        event
        for event in events_of(manifest, store, "packet_adjudicated")
        if event.target_id == "iface:b:rf0"
    ]
    in_flight = next(
        event for event in adjudicated if event.payload["tx_start_s"] == pytest.approx(0.15)
    )
    assert in_flight.payload["chunk_count"] == 2

    jam_distance_m = math.hypot(80.0, 10.0 - 1.5)
    jam_power_dbm = 30.0 - log_distance_path_loss_db(jam_distance_m, 2.4e9, exponent=3.0)
    clean = clean_sinr_db(2.4e9)
    jammed = (
        20.0
        - log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0)
        - 10.0 * math.log10(db_to_linear(NOISE_DBM) + db_to_linear(jam_power_dbm))
    )
    jammed_for_s = 0.1505 - 0.15
    weights = [jammed_for_s, AIRTIME_S - jammed_for_s]
    expected = -10.0 * math.log10(
        sum(w * db_to_linear(-s) for s, w in zip([jammed, clean], weights, strict=True)) / AIRTIME_S
    )
    record = next(
        r for r in link_records(manifest, store) if abs(r.sim_time_s - (0.15 + AIRTIME_S)) < 1e-9
    )
    assert_close(value_of(record, "effective_sinr_db"), expected)
    # The jammed 0.5 ms still dominates the EESM: the packet is lost, and reported as jammed.
    assert not record.delivered_hop
    assert record.failure_reason is FailureReasonCode.JAMMING_DOMINANT
    assert value_of(record, "effective_sinr_db") < 6.0
    later = [r for r in link_records(manifest, store) if r.sim_time_s > 0.16]
    assert later and all(r.delivered_hop and r.interference_dbm is None for r in later)
    earlier = [r for r in link_records(manifest, store) if r.sim_time_s < 0.15]
    assert earlier and all(r.failure_reason is FailureReasonCode.JAMMING_DOMINANT for r in earlier)


def test_a_slot_table_commit_applies_at_the_next_frame_boundary(
    store: SqliteArtifactStore,
) -> None:
    builder = ScenarioBuilder("slot-table", duration_s=0.4).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]})
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_profiles(terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=20.0)
    plan = store_plan(compile_plan(builder.build()), store)
    table = {"frame_duration_s": 0.02, "slots_per_frame": 4, "tx_slots": [1]}
    hook = ScriptedHook(
        plan={0.12: [knob_commit(interface_target("a"), "tdma.slot_table", table, apply_at_s=0.12)]}
    )

    manifest = run(plan, store, control_hook=hook)

    applied = events_of(manifest, store, "knob_commit_applied")
    assert [event.sim_time_s for event in applied] == [0.15]  # first frame boundary after 0.12
    assert applied[0].payload["waited_for_boundary"] is True
    times = [round(r.sim_time_s, 6) for r in link_records(manifest, store)]
    before = [t for t in times if t < 0.15]
    after = [t for t in times if t >= 0.15]
    assert before == [round(0.05 * k + AIRTIME_S, 6) for k in range(3)]

    # New grid: 5 ms cells, transmitting in the cells whose index is 1 modulo 4 (0.165 s,
    # 0.185 s, 0.205 s, ...). A packet waits for the first such cell at or after its arrival.
    def next_slot(arrival_s: float) -> float:
        cell = max(math.ceil((arrival_s - 0.165) / 0.02 - 1e-9), 0)
        return round(0.165 + 0.02 * cell + AIRTIME_S, 6)

    assert after[:4] == [next_slot(0.15 + 0.05 * k) for k in range(4)]
    assert after[:2] == [round(0.165 + AIRTIME_S, 6), round(0.205 + AIRTIME_S, 6)]


def test_a_manifest_dirty_graph_is_recomputed_even_when_the_commit_declares_none(
    store: SqliteArtifactStore,
) -> None:
    builder, _ = jammed_link()
    plan = store_plan(compile_plan(builder.build()), store)
    lazy = knob_commit(
        interface_target("b"),
        "radio.center_freq_hz",
        HOPPED_HZ,
        apply_at_s=0.1,
        dirty=(DirtyGraphKind.NONE,),
    )
    hook = ScriptedHook(plan={0.1: [lazy]})

    manifest = run(plan, store, control_hook=hook)

    recomputed = events_of(manifest, store, "interference_graph_recomputed")
    assert [event.payload["scope"] for event in recomputed] == ["all", "interfaces"]
    assert ("iface:j:rf0", "iface:b:rf0") in {tuple(p) for p in recomputed[1].payload["removed"]}


# --------------------------------------------------------------------------
# The other writable knobs
# --------------------------------------------------------------------------


def plain_link(
    *, antenna: str = "ant.isotropic.v1", antenna_params: dict[str, Any] | None = None
) -> ScenarioBuilder:
    builder = ScenarioBuilder("knob-values", duration_s=0.4).with_profiles(
        terminal_profile(
            "node-a",
            stack_params={**SLOT, "tx_slots": [0]},
            antenna=antenna,
            antenna_params=antenna_params,
        ),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=20.0)
    return builder


def split_around(
    records: list[PacketEventRecord], applied_at_s: float
) -> tuple[list[PacketEventRecord], list[PacketEventRecord]]:
    """Records adjudicated before the commit applied, and those of packets sent afterwards."""
    return (
        [record for record in records if record.sim_time_s <= applied_at_s + 1e-9],
        [record for record in records if record.sim_time_s > applied_at_s + 1e-9],
    )


def test_tx_power_and_mcs_commits_change_the_packets_transmitted_after_the_boundary(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(compile_plan(plain_link().build()), store)
    hook = ScriptedHook(
        plan={
            0.1: [
                knob_commit(interface_target("a"), "radio.tx_power_dbm", 30.0, apply_at_s=0.1),
                knob_commit(interface_target("a"), "radio.mcs", 0, apply_at_s=0.1),
            ]
        }
    )

    manifest = run(plan, store, control_hook=hook)
    records = link_records(manifest, store)
    before, after = split_around(records, 0.1 + AIRTIME_S)

    link_loss_db = log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0)
    assert before and all(
        value_of(record, "rx_power_dbm") == pytest.approx(20.0 - link_loss_db) for record in before
    )
    # 10 dB more transmit power, and the slower MCS 0 lengthens every packet to 4.288 ms.
    mcs0_airtime_s = 24 * 8 / 1e6 + 512 * 8 / 1e6
    assert after and all(
        value_of(record, "rx_power_dbm") == pytest.approx(30.0 - link_loss_db) for record in after
    )
    # The packet already on the air at 0.1 s kept MCS 2; the next ones carry MCS 0.
    assert [round(record.sim_time_s, 6) for record in after[:2]] == [
        round(0.15 + mcs0_airtime_s, 6),
        round(0.20 + mcs0_airtime_s, 6),
    ]


def test_antenna_pointing_commit_steers_the_beam_between_packets(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(
        compile_plan(
            plain_link(
                antenna="ant.directional.v1", antenna_params={"pointing_az_deg": 0.0}
            ).build()
        ),
        store,
    )
    hook = ScriptedHook(
        plan={
            0.1: [
                knob_commit(interface_target("a"), "antenna.pointing_az_deg", 180.0, apply_at_s=0.1)
            ]
        }
    )

    manifest = run(plan, store, control_hook=hook)
    before, after = split_around(link_records(manifest, store), 0.1 + AIRTIME_S)

    link_loss_db = log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0)
    # On boresight the built-in parabolic pattern gives its 18 dB peak gain ...
    assert before and all(
        value_of(record, "rx_power_dbm") == pytest.approx(20.0 + 18.0 - link_loss_db)
        for record in before
    )
    # ... and 180 degrees off it is limited by the 20 dB front-to-back ratio.
    assert after and all(
        value_of(record, "rx_power_dbm") == pytest.approx(20.0 - 2.0 - link_loss_db)
        for record in after
    )


# --------------------------------------------------------------------------
# Rejected commits
# --------------------------------------------------------------------------


def test_invalid_commits_fail_the_run_before_any_value_is_written(
    store: SqliteArtifactStore,
) -> None:
    good = knob_commit(interface_target("a"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.1)
    cases: dict[str, tuple[Any, type[Exception], str]] = {
        "unknown knob": (
            good.model_copy(update={"knob_id": "radio.bogus"}),
            CapabilityMismatchError,
            "not declared",
        ),
        "boundary override": (
            good.model_copy(update={"apply_boundary": ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT}),
            SemanticValidationError,
            "declared boundary",
        ),
        "invalid value": (
            good.model_copy(update={"value": -1.0}),
            SchemaValidationError,
            "failed JSON Schema validation",
        ),
        "wrong target level": (
            good.model_copy(update={"target_id": "node:a"}),
            SemanticValidationError,
            "level",
        ),
        "unknown target": (
            good.model_copy(update={"target_id": "iface:nobody:rf0"}),
            ResourceNotFoundError,
            "unknown",
        ),
        "not a jammer": (
            knob_commit(interface_target("a"), "jammer.enabled", True, apply_at_s=0.1),
            ResourceNotFoundError,
            "no jammer",
        ),
    }

    class FixedHook(ScriptedHook):
        """Returns the commit exactly as written, without re-dating it."""

        def execute_decision_point(self, sim_time_s: float, engine: Any) -> list[Any]:
            self.decision_times.append(sim_time_s)
            return list(self.plan.get(sim_time_s, ()))

    for label, (commit, error_type, message) in cases.items():
        plan = store_plan(compile_plan(plain_link().build()), store)
        runner = SimulationRunner()

        with pytest.raises(error_type, match=message):
            hook = FixedHook(plan={0.1: [commit]})
            runner(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook)

        assert runner.history[-1] is RunnerState.RUN_FAILED, label


def test_a_commit_dated_in_the_past_is_rejected(store: SqliteArtifactStore) -> None:
    plan = store_plan(compile_plan(plain_link().build()), store)
    stale = knob_commit(interface_target("a"), "radio.center_freq_hz", HOPPED_HZ, apply_at_s=0.05)

    class LateHook(ScriptedHook):
        def execute_decision_point(self, sim_time_s: float, engine: Any) -> list[Any]:
            self.decision_times.append(sim_time_s)
            return [stale]  # decided at 0.1 s but dated 0.05 s

    with pytest.raises(SemanticValidationError, match="before the current virtual time"):
        run(plan, store, control_hook=LateHook(plan={0.1: []}))


def test_a_slot_table_change_disarms_opportunities_armed_on_the_previous_grid(
    store: SqliteArtifactStore,
) -> None:
    """A backlogged interface must not transmit once more on the slot it just lost."""
    builder = ScenarioBuilder("slot-rearm", duration_s=0.4).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=200.0)  # far more than one packet per frame
    plan = store_plan(compile_plan(builder.build()), store)
    table = {"frame_duration_s": 0.02, "slots_per_frame": 4, "tx_slots": [1]}
    hook = ScriptedHook(
        plan={0.12: [knob_commit(interface_target("a"), "tdma.slot_table", table, apply_at_s=0.12)]}
    )

    manifest = run(plan, store, control_hook=hook)
    records = link_records(manifest, store)

    starts = [round(record.sim_time_s - AIRTIME_S, 9) for record in records]
    # Before the change: every 50 ms. After it (from 0.15 s): only the new 5 ms cells with
    # index 1 modulo 4, i.e. 0.165 s, 0.185 s, 0.205 s, ... and never the lost 0.15 s slot.
    assert [s for s in starts if s < 0.15] == [round(0.05 * k, 9) for k in range(3)]
    assert [s for s in starts if s > 0.12] == [round(0.165 + 0.02 * k, 9) for k in range(12)]
