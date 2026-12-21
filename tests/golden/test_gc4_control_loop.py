"""GC-4 — the tick-batched control loop: a cross-stage ``Control Blackboard`` handoff, a ``Δt``
delayed knob commit that waits for its boundary and recomputes only what it dirtied, disjoint
scopes that coexist, and the overlapping writers and per-packet triggers the compiler refuses.

The victim link is jammed on the band it shares with a barrage jammer. The official
``SpectrumSensingPolicy`` (stage ``sensing``) publishes the jammed band on the ``Control
Blackboard``; the official ``AntiJammingHopPolicy`` (stage ``spectrum_control``) reads it at the
same virtual timestamp and moves both ends of the link off that band.
"""

from __future__ import annotations

from typing import Any

import pytest

from wsim.contracts import (
    ControlReplayEntry,
    ControlScope,
    ExperimentSpec,
    InterfaceTargetRef,
    JobStatus,
    ScenarioSpec,
    SingleWriterConflictError,
    TriggerKind,
    TriggerPolicy,
    TriggerPolicyViolationError,
    WsimError,
)
from wsim.gateway import GatewayClient
from wsim.scheduler import RunExecutor, run_experiment
from wsim.store import SqliteArtifactStore

from .support import (
    ANALYZER,
    HOP_BAND,
    control_log,
    events_of,
    jammed_link,
    jammed_link_builder,
    lenient_hop,
    lenient_sensing,
    noise_dbm,
    packet_records,
    path_loss_db,
    value_of,
    victims_scope,
)

A_RF0, B_RF0 = "iface:a:rf0", "iface:b:rf0"
CENTER_FREQ = "radio.center_freq_hz"
#: ``Δt`` of the hop policy: its commits fall due while the packet of the 0.15 s slot is on the air.
DELAY_S = 0.0505
#: Time one 24-byte header and one 512-byte packet take on a 4 MHz TDMA slot.
AIRTIME_S = 24 * 8 / 1e6 + 512 * 8 / 4e6
#: The SINR of the link once it sits on a band the jammer does not occupy.
CLEAN_HOPPED_SINR_DB = 20.0 - path_loss_db(60.0, HOP_BAND[0]) - noise_dbm()
OCCUPANCY = "spectrum_occupancy"


def controlled_link(*, sensing_every_ms: float = 100.0) -> ScenarioSpec:
    """The jammed victim link under the official ``sensing -> spectrum_control`` loop."""
    sensing = TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=sensing_every_ms)
    return (
        jammed_link_builder()
        .with_control("sensing", lenient_sensing(), scope=victims_scope(), trigger=sensing)
        .with_control("hop", lenient_hop(delay_s=DELAY_S), scope=victims_scope())
        .build()
    )


def estimate(entry: ControlReplayEntry, target_id: str) -> dict[str, Any]:
    """The ``spectrum_occupancy`` estimate a sensing entry published for ``target_id``."""
    published: dict[str, Any] = entry.blackboard_writes.get(target_id, {}).get(OCCUPANCY, {})
    return published


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------


def test_gc4a_sensing_hands_the_jammed_band_to_the_hopping_stage_on_the_control_blackboard(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    mitigated = executor.run_scenario(controlled_link(), store)

    log = control_log(store, mitigated)
    sensing = [entry for entry in log if entry.instance_id == "sensing"]
    hopping = [entry for entry in log if entry.instance_id == "hop"]
    # Nothing has been received at t = 0; the first reception shows the jammer at t = 0.1.
    assert estimate(sensing[0], B_RF0)["jammed"] is False
    jammed = estimate(sensing[1], B_RF0)
    assert jammed["jammed"] is True
    assert jammed["jammed_band_hz"] == pytest.approx([2.39e9, 2.41e9])
    assert jammed["i_over_n_db"] > 0.0
    # The downstream stage acts at the same virtual timestamp it was told about the jammer.
    assert [(entry.sim_time_s, len(entry.actions)) for entry in hopping] == [
        (0.0, 0),
        (0.1, 2),
        (0.2, 0),
        (0.3, 0),
        (0.4, 0),
        (0.5, 0),
    ]
    assert [(action.target_id, action.knob_writes) for action in hopping[1].actions] == [
        (A_RF0, {CENTER_FREQ: HOP_BAND[0]}),
        (B_RF0, {CENTER_FREQ: HOP_BAND[0]}),
    ]
    # The estimate published right after the hop is stale — it was measured on the old channel —
    # and the one after that is clean: the policy hopped exactly once, with no ping-pong.
    assert estimate(sensing[2], B_RF0)["stale"] is True
    assert estimate(sensing[3], B_RF0)["jammed"] is False


def test_gc4b_the_hop_takes_effect_after_its_delay_at_the_tx_boundary_and_recomputes_only_that(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    mitigated = executor.run_scenario(controlled_link(), store)

    scheduled = events_of(store, mitigated, "knob_commit_scheduled")
    assert [(event.sim_time_s, event.target_id) for event in scheduled] == [
        (0.1, A_RF0),
        (0.1, B_RF0),
    ]
    assert [event.payload["apply_at_s"] for event in scheduled] == pytest.approx([0.1505, 0.1505])
    assert {event.payload["apply_boundary"] for event in scheduled} == {"next_tx_boundary"}
    assert {tuple(event.payload["dirty_graphs"]) for event in scheduled} == {
        ("interference_graph",)
    }
    applied = events_of(store, mitigated, "knob_commit_applied")
    # Δt put the commits due at 0.1505 s, while the packet of the 0.15 s slot is on the air: they
    # waited for the boundary — the instant both interfaces were idle again — and not before.
    assert {event.target_id for event in applied} == {A_RF0, B_RF0}
    assert all(
        event.sim_time_s == pytest.approx(0.15 + AIRTIME_S)
        and event.payload["waited_for_boundary"] is True
        for event in applied
    )
    # Incremental recomputation around the two hopped interfaces only — never a full rebuild.
    recomputed = events_of(store, mitigated, "interference_graph_recomputed")
    assert [event.payload["scope"] for event in recomputed] == ["all", "interfaces", "interfaces"]
    assert [event.payload["interfaces"] for event in recomputed[1:]] == [[A_RF0], [B_RF0]]


def test_gc4c_hopping_off_the_jammed_channel_restores_delivery_and_an_experiment_sees_the_gain(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    baseline = executor.run_scenario(jammed_link(), store)
    mitigated = executor.run_scenario(controlled_link(), store)
    records = packet_records(store, mitigated)

    hopped_at = 0.15 + AIRTIME_S
    before = [record for record in records if record.sim_time_s < hopped_at]
    after = [record for record in records if record.sim_time_s > hopped_at]
    assert before and all(record.failure_reason is not None for record in before)
    assert after and all(record.delivered_hop for record in after)
    for record in after:
        assert record.interference_dbm is None
        assert value_of(record, "effective_sinr_db") == pytest.approx(CLEAN_HOPPED_SINR_DB)
    # The packets lost while the hop was pending were retransmitted after it and got through.
    assert mitigated.metrics_summary.total_e2e_packets_delivered == (
        mitigated.metrics_summary.total_e2e_packets_sent
    )
    assert baseline.metrics_summary.e2e_delivery_ratio == 0.0
    assert mitigated.metrics_summary.e2e_delivery_ratio == 1.0
    assert mitigated.metrics_summary.control_fallback_count == 0

    # The same gain, measured by an experiment against the run it names as its baseline.
    report = run_experiment(
        ExperimentSpec(
            experiment_id="gc-4-baseline",
            scenario=controlled_link(),
            sweep_params={"plugin_bindings.sensing.trigger.interval_ms": [100.0, 200.0]},
            seed_list=(42,),
            baseline_run_id=baseline.run_id,
        ),
        store,
        executor=executor,
    )
    assert report.status == "succeeded" and report.succeeded == 2
    # Deciding every 100 ms, the hop restores every packet; deciding every 200 ms it comes one
    # decision later and one of the six flow packets exhausts its attempts first.
    every_100_ms, every_200_ms = report.variants
    deltas = []
    for variant in report.variants:
        analysis = variant.analysis_reports[ANALYZER]
        assert analysis["baseline"]["run_id"] == baseline.run_id
        assert analysis["baseline"]["metrics"]["delivery_ratio"] == 0.0
        assert analysis["comparison"]["verdict"] == "improved"
        deltas.append(analysis["comparison"]["delivery_ratio_delta"])
    assert deltas == [1.0, pytest.approx(5 / 6)]
    # Deciding every 100 ms, four transmissions are lost before the hop takes effect; the
    # unmitigated link loses twelve.
    assert every_100_ms.analysis_reports[ANALYZER]["comparison"]["failure_reasons_delta"] == {
        "JAMMING_DOMINANT": -8
    }
    # A decision is an instant at which the runner paused the engine for the control loop. The
    # sweep slows sensing only; the hop policy still decides every 100 ms, so both variants pause
    # the engine six times, and no decision was ever answered by a fallback.
    for variant in report.variants:
        assert variant.metrics_summary is not None
        assert variant.metrics_summary.control_decisions_count == 6
        assert variant.metrics_summary.control_fallback_count == 0


# --------------------------------------------------------------------------
# What the compiler lets coexist, and what it refuses
# --------------------------------------------------------------------------


def own_interface(node_id: str) -> ControlScope:
    return ControlScope(interface_refs=(InterfaceTargetRef(node_id=node_id, interface_id="rf0"),))


def test_gc4d_disjoint_scopes_coexist_while_overlapping_writers_and_per_packet_triggers_are_refused(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    # Two instances of one policy, each owning the frequency of its own Radio Interface.
    disjoint = (
        jammed_link_builder()
        .with_control("sensing", lenient_sensing(), scope=victims_scope())
        .with_control("hop-a", lenient_hop(delay_s=DELAY_S), scope=own_interface("a"))
        .with_control("hop-b", lenient_hop(delay_s=DELAY_S), scope=own_interface("b"))
        .build()
    )
    coexists = gateway.validate(disjoint)
    assert coexists.valid, coexists.error
    job = gateway.wait_for_job(gateway.submit_scenario(disjoint).job_id)

    assert job.status is JobStatus.SUCCEEDED and job.target_ref_id
    recorded = gateway.get_run(job.target_ref_id)
    # Each controller wrote the frequency of its own Radio Interface and of nobody else's: the
    # arbitration held at run time, with no single-writer violation and no fallback.
    assert recorded.metrics_summary.control_fallback_count == 0
    writers = {
        action.target_id: entry.instance_id
        for entry in control_log(store, recorded)
        if entry.instance_id.startswith("hop-")
        for action in entry.actions
    }
    assert set(writers.values()) == {"hop-b"}  # only b heard the jammer; a only transmits
    assert writers == {B_RF0: "hop-b"}
    plan = coexists.build_plan
    assert plan is not None
    assert plan.scoped_knob_owners == {
        f"{A_RF0}::{CENTER_FREQ}": "hop-a",
        f"{B_RF0}::{CENTER_FREQ}": "hop-b",
    }

    refused: dict[str, tuple[ScenarioSpec, type[WsimError], str]] = {
        # The same knob on the same target, written by two controllers.
        "overlapping-writers": (
            jammed_link_builder()
            .with_control("hop-north", lenient_hop(), scope=victims_scope())
            .with_control("hop-south", lenient_hop(), scope=victims_scope())
            .build(),
            SingleWriterConflictError,
            "SINGLE_WRITER_CONFLICT",
        ),
        # A policy asked to fire on every packet reception.
        "per-packet-trigger": (
            jammed_link_builder()
            .with_control(
                "sensing",
                lenient_sensing(),
                scope=victims_scope(),
                trigger=TriggerPolicy(
                    kind=TriggerKind.WINDOWED_EVENT,
                    event_kind="on_packet_rx",
                    min_cooldown_ms=100.0,
                ),
            )
            .build(),
            TriggerPolicyViolationError,
            "TRIGGER_POLICY_VIOLATION",
        ),
    }
    for name, (scenario, error_class, code) in refused.items():
        validation = gateway.validate(scenario)
        with pytest.raises(error_class) as raised:
            gateway.submit_scenario(scenario)

        assert validation.valid is False and validation.error is not None, name
        assert validation.error.error_code == code, name
        assert type(raised.value) is error_class and raised.value.http_status == 422, name
