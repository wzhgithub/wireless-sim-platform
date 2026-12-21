"""PHY numerics of the Unified Per-Packet Adjudication Chain, observed through the packet trace."""

from __future__ import annotations

from wsim.contracts import RunnerState
from wsim.store import SqliteArtifactStore

from .support import (
    assert_close,
    compile_plan,
    log_distance_path_loss_db,
    noise_dbm,
    read_trace,
    run,
    single_link_scenario,
    store_plan,
)


def test_single_tdma_link_delivers_every_packet_through_the_chain(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(compile_plan(single_link_scenario(distance_m=60.0)), store)

    manifest = run(plan, store)
    records = read_trace(manifest, store)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    metrics = manifest.metrics_summary
    assert metrics.total_e2e_packets_sent == 20
    assert metrics.total_e2e_packets_delivered == 20
    assert len(records) == metrics.total_hop_transmissions == metrics.total_hop_successes == 20
    assert metrics.e2e_delivery_ratio == 1.0
    assert metrics.failure_reason_counts == {}
    assert all(
        record.delivered_hop and record.delivered_e2e and record.failure_reason is None
        for record in records
    )

    first = records[0]
    assert first.lineage.flow_id == "f"
    assert first.lineage.flow_packet_id == "f#000001"
    assert (first.lineage.hop_id, first.lineage.attempt_id) == (0, 1)
    assert first.lineage.transmission_id == "f#000001.h0"
    assert (first.src_node_id, first.src_interface_id) == ("a", "rf0")
    assert (first.dst_node_id, first.dst_interface_id) == ("b", "rf0")

    # Wanted power: transmit power minus log-distance loss (isotropic antennas, same band).
    rx_power_dbm = 20.0 - log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0)
    assert_close(first.rx_power_dbm, rx_power_dbm)
    assert_close(first.noise_dbm, noise_dbm(20e6))
    assert first.interference_dbm is None  # no interferer was coupled
    assert_close(first.effective_sinr_db, rx_power_dbm - noise_dbm(20e6))
    assert first.per == 0.0  # far above the MCS 2 threshold of the built-in PER curve
    assert first.rng_stream_id == "crc/f#000001.h0/a1"
