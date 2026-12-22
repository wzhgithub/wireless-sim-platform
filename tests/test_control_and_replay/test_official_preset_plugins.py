"""The plugins the official preset bundles name: the two preset control policies and the
delivery-stats analyzer, each through its public contract.

``spectrum.power_control`` (``TxPowerControlPolicy``) and ``jam.reactive``
(``ReactiveJammingPolicy``) are the reference controllers the ``wsim.tdma-backbone`` and
``wsim.red-blue-jamming`` bundles bind; ``analyzer.delivery_stats`` (``DeliveryStatsAnalyzer``)
is the delivery report both of them name. Everything here goes through the frozen plugin
contracts — ``on_tick_batch`` / ``fallback_batch`` / ``analyze`` — never through a private
helper of the implementation.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from plugins_examples.analyzers import (
    DELIVERY_STATS,
    DELIVERY_STATS_VERSION,
    DeliveryStatsAnalyzer,
)
from plugins_examples.control_policies import (
    OCCUPANCY_TOPIC,
    ReactiveJammingPolicy,
    TxPowerControlPolicy,
    reactive_jamming_manifest,
)
from wsim.contracts import (
    CpuArch,
    FailureReasonCode,
    PacketEventRecord,
    PacketLineage,
    RunManifest,
    SimViewSnapshot,
)
from wsim.runtime import CENTRALIZED_STATE_KEY, FrozenBlackboard, write_packet_trace_parquet

POWER = "radio.tx_power_dbm"
A_RF0 = "iface:a:rf0"
B_RF0 = "iface:b:rf0"
J_RF0 = "iface:j:rf0"
NOISE = -96.0


def view(target_id: str, **metrics: float) -> SimViewSnapshot:
    """A read-only engine view of one Radio Interface carrying exactly ``metrics``."""
    return SimViewSnapshot(
        sim_time_s=1.0,
        target_id=target_id,
        node_metrics={name: float(value) for name, value in metrics.items()},
    )


def estimate(**overrides: Any) -> dict[str, Any]:
    """A ``spectrum_occupancy`` estimate of a victim on the access band, as sensing publishes it."""
    payload: dict[str, Any] = {
        "observed_at_s": 1.0,
        "center_freq_hz": 2.4e9,
        "interference_dbm": -67.0,
        "noise_dbm": NOISE,
        "sinr_db": None,
        "i_over_n_db": 29.0,
        "jammed": True,
        "stale": False,
        "jammed_band_hz": [2.39e9, 2.41e9],
    }
    payload.update(overrides)
    return {OCCUPANCY_TOPIC: payload}


def board(state: Mapping[str, Mapping[str, Any]]) -> FrozenBlackboard:
    return FrozenBlackboard({target: dict(topics) for target, topics in state.items()})


def decide(
    policy: TxPowerControlPolicy | ReactiveJammingPolicy,
    views: Mapping[str, SimViewSnapshot],
    *,
    blackboard: Mapping[str, Mapping[str, Any]] | None = None,
    params: Mapping[str, Any] | None = None,
    states: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """One tick batch through the policy's public contract, in ``centralized`` shape."""
    return policy.on_tick_batch(
        1.0,
        dict(views),
        {CENTRALIZED_STATE_KEY: dict(states or {})},
        board(blackboard or {}),
        {},
        dict(params or {}),
    )


def knob_of(actions: Mapping[str, Any], target_id: str) -> Any:
    """The one knob value ``actions`` writes on ``target_id``."""
    assert set(actions[target_id].knob_writes) == {POWER}
    return actions[target_id].knob_writes[POWER]


# --------------------------------------------------------------------------
# spectrum.power_control — TxPowerControlPolicy
# --------------------------------------------------------------------------


def test_the_power_controller_decides_nothing_before_any_sinr_is_observed() -> None:
    """No adjudicated reception yet: the controller has nothing to steer on and moves nothing."""
    actions, _, writes = decide(
        TxPowerControlPolicy(), {A_RF0: view(A_RF0, tx_power_dbm=18.0, center_freq_hz=2.4e9)}
    )

    assert actions == {}
    assert writes == {}


def test_the_power_controller_steps_towards_its_target_from_the_view_power() -> None:
    """SINR 3 dB under the target: one whole step up from the power the view reports."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=9.0)},
        blackboard={A_RF0: estimate(jammed=False)},
    )

    assert knob_of(actions, A_RF0) == 21.0


def test_the_power_controller_takes_at_most_three_steps_per_decision() -> None:
    """A 12 dB error is seven steps' worth: the controller still moves at most three."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=0.0)},
        blackboard={A_RF0: estimate(jammed=False)},
    )
    assert knob_of(actions, A_RF0) == 21.0

    low, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=30.0, sinr_db=40.0)},
        blackboard={A_RF0: estimate(jammed=False)},
    )
    assert knob_of(low, A_RF0) == 27.0


def test_the_power_controller_stays_inside_its_power_bounds() -> None:
    high, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=29.0, sinr_db=0.0)},
        blackboard={A_RF0: estimate(jammed=False)},
    )
    assert knob_of(high, A_RF0) == 30.0

    low, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=1.0, sinr_db=40.0)},
        blackboard={A_RF0: estimate(jammed=False)},
    )
    assert knob_of(low, A_RF0) == 0.0


def test_the_power_controller_never_raises_into_a_jammed_band() -> None:
    """A jammed band is not won by transmitting louder: the raise is withheld, unchanged stays."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=9.0)},
        blackboard={A_RF0: estimate()},
    )

    assert actions == {}


def test_the_power_controller_may_lower_while_jammed_but_not_raise() -> None:
    """SINR far above target while jammed: the band is given back, the power goes down."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=24.0, sinr_db=30.0)},
        blackboard={A_RF0: estimate()},
    )

    assert knob_of(actions, A_RF0) == 21.0


def test_a_stale_estimate_does_not_hold_the_power_down() -> None:
    """Right after a channel change the estimate is stale: the controller may raise again."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=9.0, center_freq_hz=2.43e9)},
        blackboard={A_RF0: estimate(stale=True)},
    )

    assert knob_of(actions, A_RF0) == 21.0


def test_the_power_controller_starts_from_its_initial_power_without_a_view_power() -> None:
    """An engine that does not report ``tx_power_dbm``: the controller starts from the parameter."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, sinr_db=9.0)},
        blackboard={A_RF0: estimate(jammed=False)},
        params={"initial_tx_power_dbm": 22.0},
    )

    assert knob_of(actions, A_RF0) == 25.0


def test_the_power_controller_leaves_an_interface_already_at_its_command() -> None:
    """The command equals the view's power (SINR half a step from the target): no write."""
    actions, _, _ = decide(
        TxPowerControlPolicy(),
        {A_RF0: view(A_RF0, tx_power_dbm=21.0, sinr_db=12.2)},
        blackboard={A_RF0: estimate(jammed=False)},
    )

    assert actions == {}


def test_the_power_controller_decides_for_every_interface_of_its_batch() -> None:
    views = {
        A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=9.0),
        B_RF0: view(B_RF0, tx_power_dbm=18.0, sinr_db=13.0),
    }
    actions, _, _ = decide(
        TxPowerControlPolicy(), views, blackboard={A_RF0: estimate(jammed=False)}
    )

    assert knob_of(actions, A_RF0) == 21.0
    assert knob_of(actions, B_RF0) == 17.0  # 13 dB is half a step under: round(-1.0) is -1


def test_the_power_controller_fallback_changes_nothing() -> None:
    assert TxPowerControlPolicy().fallback_batch(1.0, (A_RF0,), "timeout") == {}


def test_the_power_controller_rejects_a_parameter_that_is_not_a_number() -> None:
    with pytest.raises(Exception, match="target_sinr_db"):
        decide(
            TxPowerControlPolicy(),
            {A_RF0: view(A_RF0, tx_power_dbm=18.0, sinr_db=9.0)},
            params={"target_sinr_db": "loud"},
        )


# --------------------------------------------------------------------------
# jam.reactive — ReactiveJammingPolicy
# --------------------------------------------------------------------------


def test_the_reactive_jammer_stands_by_while_no_victim_is_active() -> None:
    """No sensing estimate anywhere: the jammer holds its fire and writes its standby power."""
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
    )

    assert knob_of(actions, J_RF0) == 0.0


def test_the_reactive_jammer_goes_active_while_a_victim_is_on_the_band() -> None:
    """A victim on the jammer's band reports a SINR: the jammer transmits at its active power."""
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0)},
    )

    assert knob_of(actions, J_RF0) == 30.0


def test_the_reactive_jammer_remembers_its_active_power_across_a_standby() -> None:
    """Standing by must not lose the active level: the state the policy returns keeps it, so the
    interface goes back to the power it jammed with, not to the power it stood by at."""
    policy = ReactiveJammingPolicy()
    first, first_states, _ = decide(
        policy, {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)}
    )
    assert knob_of(first, J_RF0) == 0.0

    state = first_states[CENTRALIZED_STATE_KEY]
    active, _, _ = decide(
        policy,
        {J_RF0: view(J_RF0, tx_power_dbm=0.0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0)},
        states=state,
    )

    assert knob_of(active, J_RF0) == 30.0


def test_the_reactive_jammer_uses_the_active_power_parameter_when_given() -> None:
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=0.0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0)},
        params={"active_tx_power_dbm": 25.0},
    )

    assert knob_of(actions, J_RF0) == 25.0


def test_the_reactive_jammer_starts_from_its_initial_power_without_a_view_power() -> None:
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0)},
        params={"initial_tx_power_dbm": 33.0},
    )

    assert knob_of(actions, J_RF0) == 33.0


def test_a_victim_outside_the_jammer_band_leaves_it_on_standby() -> None:
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0, center_freq_hz=5.8e9)},
    )

    assert knob_of(actions, J_RF0) == 0.0


def test_a_stale_estimate_or_a_victim_without_a_reception_leaves_it_on_standby() -> None:
    for bad in (
        estimate(sinr_db=5.0, stale=True),
        estimate(sinr_db=5.0, stale=True, center_freq_hz=2.43e9),
        estimate(),  # the victim has adjudicated no reception, so it reports no SINR
    ):
        actions, _, _ = decide(
            ReactiveJammingPolicy(),
            {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
            blackboard={B_RF0: bad},
        )
        assert knob_of(actions, J_RF0) == 0.0, bad


def test_the_jammer_ignores_the_estimates_of_its_own_interfaces() -> None:
    """Whatever the blackboard says about the jammer's own targets never counts as a victim."""
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
        blackboard={J_RF0: estimate(sinr_db=5.0)},
    )

    assert knob_of(actions, J_RF0) == 0.0


def test_the_reactive_jammer_leaves_an_interface_already_at_its_command() -> None:
    """A jammer already transmitting at its active power while a victim is active: no write."""
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
        blackboard={B_RF0: estimate(sinr_db=5.0)},
    )

    assert actions == {}


def test_the_reactive_jammer_fallback_keeps_whatever_the_interface_is_doing() -> None:
    assert ReactiveJammingPolicy().fallback_batch(1.0, (J_RF0,), "timeout") == {}


def test_the_reactive_jammer_rejects_a_parameter_that_is_not_a_number() -> None:
    with pytest.raises(Exception, match="standby_tx_power_dbm"):
        decide(
            ReactiveJammingPolicy(),
            {J_RF0: view(J_RF0, tx_power_dbm=30.0, center_freq_hz=2.4e9)},
            params={"standby_tx_power_dbm": "silent"},
        )


def test_the_jammer_decides_nothing_without_a_channel_and_requires_one_of_the_engine() -> None:
    """Its band is the channel its view reports: with none there is nothing to decide, ever. So the
    manifest names that observable, and the compiler refuses an engine that publishes none."""
    actions, _, _ = decide(
        ReactiveJammingPolicy(),
        {J_RF0: view(J_RF0, tx_power_dbm=30.0)},
        blackboard={B_RF0: estimate(sinr_db=10.0)},
    )

    assert actions == {}
    assert reactive_jamming_manifest().requires_observables == ("center_freq_hz",)


# --------------------------------------------------------------------------
# analyzer.delivery_stats — DeliveryStatsAnalyzer
# --------------------------------------------------------------------------


def record(
    at_s: float,
    flow_id: str,
    packet: str,
    *,
    hop: int = 0,
    delivered_hop: bool,
    delivered_e2e: bool = False,
    failure: FailureReasonCode | None = None,
) -> PacketEventRecord:
    return PacketEventRecord(
        sim_time_s=at_s,
        lineage=PacketLineage(
            flow_id=flow_id,
            flow_packet_id=packet,
            hop_id=hop,
            transmission_id=f"{packet}.h{hop}",
            attempt_id=1,
        ),
        src_node_id="a",
        src_interface_id="rf0",
        dst_node_id="b",
        dst_interface_id="rf0",
        delivered_hop=delivered_hop,
        delivered_e2e=delivered_e2e,
        effective_sinr_db=8.0,
        failure_reason=failure,
    )


RUN = RunManifest(
    run_id="run-delivery-1",
    scenario_id="delivery-example",
    engine_image_digest="engine-image",
    ns3_baseline_id="ns3-3.43-wsim-test",
    engine_capability_api="1.0.0",
    sdk_version="1.0.0",
    cpu_arch=CpuArch.LINUX_ARM64,
    scenario_canonical_digest="a" * 64,
    build_plan_digest="b" * 64,
)


@pytest.fixture
def parquet_dir(tmp_path: Path) -> Path:
    """A run's traces: one flow packet delivered over two hops, one delivered, one lost."""
    directory = tmp_path / "traces"
    directory.mkdir()
    write_packet_trace_parquet(
        (
            record(0.5, "f0", "f0#000001", delivered_hop=True),
            record(0.9, "f0", "f0#000001", hop=1, delivered_hop=True, delivered_e2e=True),
            record(1.0, "f1", "f1#000001", delivered_hop=True, delivered_e2e=True),
            record(
                2.0,
                "f1",
                "f1#000002",
                delivered_hop=False,
                failure=FailureReasonCode.LOW_SINR,
            ),
        ),
        directory / "packet_trace.parquet",
    )
    return directory


def test_the_delivery_analyzer_reports_totals_flows_and_failure_reasons(
    parquet_dir: Path,
) -> None:
    report = DeliveryStatsAnalyzer().analyze(RUN, parquet_dir)

    assert report["plugin_id"] == DELIVERY_STATS
    assert report["plugin_version"] == DELIVERY_STATS_VERSION
    assert report["run_id"] == "run-delivery-1"
    assert report["totals"] == {
        "packets_sent": 3,
        "packets_delivered": 2,
        "delivery_ratio": pytest.approx(2.0 / 3.0),
        "mean_e2e_delay_ms": 200.0,  # (400 ms over two hops + 0 ms) / 2 delivered
    }
    assert report["flows"] == [
        {
            "flow_id": "f0",
            "packets_sent": 1,
            "packets_delivered": 1,
            "delivery_ratio": 1.0,
        },
        {
            "flow_id": "f1",
            "packets_sent": 2,
            "packets_delivered": 1,
            "delivery_ratio": 0.5,
        },
    ]
    assert report["failure_reasons"] == {"LOW_SINR": 1}


def test_the_delivery_analyzer_reports_an_empty_trace_as_nothing_sent(parquet_dir: Path) -> None:
    write_packet_trace_parquet((), parquet_dir / "packet_trace.parquet")

    report = DeliveryStatsAnalyzer().analyze(RUN, parquet_dir)

    assert report["totals"] == {
        "packets_sent": 0,
        "packets_delivered": 0,
        "delivery_ratio": 0.0,
        "mean_e2e_delay_ms": 0.0,
    }
    assert report["flows"] == []
    assert report["failure_reasons"] == {}


def test_the_delivery_analyzer_reads_a_stored_trace_by_its_manifest_checksum(
    tmp_path: Path, parquet_dir: Path
) -> None:
    """The analyzer derives the trace's store-relative URI from the manifest's checksum."""
    import shutil

    from wsim.runtime import packet_trace_uri

    flat = parquet_dir / "packet_trace.parquet"
    digest = "c" * 64
    stored = tmp_path / "store" / packet_trace_uri(digest)
    stored.parent.mkdir(parents=True)
    shutil.copy(flat, stored)
    manifest = RUN.model_copy(
        update={"artifact_checksums": {"packet_trace": digest}},
    )

    report = DeliveryStatsAnalyzer().analyze(manifest, tmp_path / "store")

    assert report["totals"]["packets_delivered"] == 2


def test_the_delivery_analyzer_needs_no_baseline(parquet_dir: Path) -> None:
    """Every report stands alone: no baseline run is required to produce one."""
    report = DeliveryStatsAnalyzer().analyze(RUN, parquet_dir)

    assert "comparison" not in report
    assert "baseline" not in report
