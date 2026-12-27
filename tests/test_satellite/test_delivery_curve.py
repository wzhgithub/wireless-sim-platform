"""The delivery curve of a run: what became of its traffic, second by second.

A run over a ``Constellation`` archives, beside its traces, one row for every second of its
simulation time: how many packets its flows offered in that second, how many of them were
delivered and how many lost, the share lost, the bytes delivered and the throughput they make over
the second, and the mean delay of the delivered packets from their generation to their arrival. It
is the result the first experiment of the satellite line reads (ADR-0015, "Three milestones and
four experiments"; Q35), and it is computed from what the engine recorded — the packet records and
the ``packet_generated`` events of the run — by :mod:`wsim.runtime.delivery_curve`, which judges
nothing itself.

A packet counts in the second in which it was generated, and it is lost when no record of the run
delivers it. So the rows add up to the run's own accounting: the packets offered are the packets
the engine counts as sent, the packets delivered those it counts as delivered, and the mean delay
over the whole run is the engine's. Nothing here reads a clock or draws a number.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from pathlib import Path

import pyarrow.parquet
import pytest

from wsim.contracts import FailureReasonCode, PacketEventRecord, PacketLineage, ScenarioSpec
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime.delivery_curve import (
    COLUMNS,
    DELIVERY_CURVE_CATEGORY,
    DeliverySecond,
    delivery_curve,
    delivery_curve_csv,
    delivery_curve_markdown,
    delivery_curve_uri,
    read_delivery_curve_parquet,
    write_delivery_curve_parquet,
)
from wsim.runtime.runner import run_simulation
from wsim.runtime.trace import (
    EVENT_TRACE_CATEGORY,
    PACKET_TRACE_CATEGORY,
    TraceEvent,
    packet_trace_uri,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
)
from wsim.store import SqliteArtifactStore

from .support import park_link_scenario
from .test_satellite_node import compile_satellite_plan, prepared

PACKET_BYTES = {"up": 128}


def delivering_link() -> ScenarioSpec:
    """The ground link of the support module, shortened to 60 m so that its five packets are
    delivered, under the test constellation: every link then carries its delay of propagation."""
    return park_link_scenario(receiver_position_m=(0.0, 60.0, 1.5))


def packet_bytes_of(spec: ScenarioSpec) -> dict[str, int]:
    return {flow_id: flow.packet_size_bytes for flow_id, flow in spec.traffic_flows.items()}


# ---------------------------------------------------------------------------
# Records and events by hand
# ---------------------------------------------------------------------------


def generated(flow_packet_id: str, at_s: float) -> TraceEvent:
    """The event the engine traces when a flow opens a packet at its source."""
    return TraceEvent(
        sim_time_s=at_s,
        event_kind="packet_generated",
        target_id="node:ue",
        payload={"flow_packet_id": flow_packet_id},
    )


def record(
    flow_packet_id: str,
    at_s: float,
    *,
    delivered: bool = False,
    failure: FailureReasonCode | None = None,
    attempt: int = 1,
) -> PacketEventRecord:
    flow_id = flow_packet_id.split("#")[0]
    return PacketEventRecord(
        sim_time_s=at_s,
        lineage=PacketLineage(
            flow_id=flow_id,
            flow_packet_id=flow_packet_id,
            hop_id=0,
            transmission_id=f"{flow_packet_id}.h0",
            attempt_id=attempt,
        ),
        src_node_id="ue",
        src_interface_id="rf0",
        dst_node_id="gw",
        dst_interface_id="rf0",
        delivered_hop=delivered,
        delivered_e2e=delivered,
        failure_reason=failure,
    )


# ---------------------------------------------------------------------------
# The measure
# ---------------------------------------------------------------------------


def test_a_packet_counts_in_the_second_it_was_generated_and_is_lost_when_nothing_delivers_it() -> (
    None
):
    """Four packets of one flow: two generated in the first second, one of them arriving after
    the second is over; one generated in the second second and lost after four attempts; one
    generated in the second second and delivered. Each counts where it was generated; the lost
    one is the one no record delivers."""
    rows = delivery_curve(
        [
            record("up#000001", 0.2035, delivered=True),
            record("up#000002", 1.0035, delivered=True),
            *(
                record(
                    "up#000003",
                    1.1 + 0.01 * attempt,
                    failure=FailureReasonCode.LINK_OUTAGE,
                    attempt=attempt,
                )
                for attempt in (1, 2, 3, 4)
            ),
            record("up#000004", 1.504, delivered=True),
        ],
        [
            generated("up#000001", 0.2),
            generated("up#000002", 0.9),
            generated("up#000003", 1.1),
            generated("up#000004", 1.5),
        ],
        packet_bytes=PACKET_BYTES,
        duration_s=2.0,
    )

    assert [row.second for row in rows] == [0, 1]
    first, second = rows
    assert (first.packets_offered, first.packets_delivered, first.packets_lost) == (2, 2, 0)
    assert first.loss_share == 0.0
    assert first.delivered_bytes == 2 * 128
    assert first.throughput_bps == pytest.approx(2 * 128 * 8.0)
    # 3.5 ms for the first packet and 103.5 ms for the one that crossed into the next second.
    assert first.mean_delay_ms == pytest.approx(53.5)
    assert (second.packets_offered, second.packets_delivered, second.packets_lost) == (2, 1, 1)
    assert second.loss_share == pytest.approx(0.5)
    assert second.delivered_bytes == 128
    assert second.throughput_bps == pytest.approx(128 * 8.0)
    assert second.mean_delay_ms == pytest.approx(4.0)


def test_the_curve_covers_every_second_and_says_nothing_of_a_second_without_traffic() -> None:
    """A run of 2.5 s has three rows, one to a second; a second in which no packet was offered
    has no share lost and no delay to report — the cells are empty, not zero."""
    rows = delivery_curve([], [], packet_bytes=PACKET_BYTES, duration_s=2.5)

    assert [row.second for row in rows] == [0, 1, 2]
    assert [row.start_s for row in rows] == [0.0, 1.0, 2.0]
    for row in rows:
        assert (row.packets_offered, row.packets_delivered, row.packets_lost) == (0, 0, 0)
        assert row.loss_share is None and row.mean_delay_ms is None
        assert row.delivered_bytes == 0 and row.throughput_bps == 0.0


def test_the_curve_adds_up_to_the_engine_s_own_accounting() -> None:
    """Over a run of the engine, the packets the rows count as offered and as delivered are the
    packets the engine counts as sent and as delivered, and the mean of the rows' delays, weighted
    by the packets delivered in each, is the engine's mean delay from generation to arrival."""
    spec = delivering_link()
    run = prepared(spec)
    run.step_until(spec.duration_s)
    output = run.collect_results()
    rows = delivery_curve(
        output.packet_records,
        run.collect_trace_events(),
        packet_bytes=packet_bytes_of(spec),
        duration_s=spec.duration_s,
    )
    metrics = output.metrics_summary

    assert metrics.total_e2e_packets_delivered > 0
    assert sum(row.packets_offered for row in rows) == metrics.total_e2e_packets_sent
    assert sum(row.packets_delivered for row in rows) == metrics.total_e2e_packets_delivered
    assert sum(row.packets_lost for row in rows) == (
        metrics.total_e2e_packets_sent - metrics.total_e2e_packets_delivered
    )
    delivered = [row for row in rows if row.packets_delivered]
    weighted = sum(row.packets_delivered * (row.mean_delay_ms or 0.0) for row in delivered)
    weighted /= sum(row.packets_delivered for row in delivered)
    assert weighted == pytest.approx(metrics.mean_e2e_delay_ms, abs=1e-9)


def test_the_same_records_in_another_order_give_the_same_curve() -> None:
    """A curve is a function of what the run recorded, not of the order in which it is read."""
    spec = delivering_link()
    run = prepared(spec)
    run.step_until(spec.duration_s)
    records = list(run.collect_results().packet_records)
    events = list(run.collect_trace_events())
    shuffled_records = list(records)
    shuffled_events = list(events)
    random.Random(7).shuffle(shuffled_records)
    random.Random(11).shuffle(shuffled_events)

    def curve(
        of_records: Sequence[PacketEventRecord], of_events: Sequence[TraceEvent]
    ) -> list[DeliverySecond]:
        return list(
            delivery_curve(
                of_records,
                of_events,
                packet_bytes={
                    flow_id: flow.packet_size_bytes for flow_id, flow in spec.traffic_flows.items()
                },
                duration_s=spec.duration_s,
            )
        )

    # The order really changed: a shuffle that left it as it was would compare a curve with itself.
    assert shuffled_records != records
    assert shuffled_events != events
    assert curve(records, events) == curve(shuffled_records, shuffled_events)


# ---------------------------------------------------------------------------
# As the run archives it and as a person reads it
# ---------------------------------------------------------------------------


def test_the_curve_is_written_and_read_back_as_a_canonical_table(tmp_path: Path) -> None:
    rows = delivery_curve(
        [record("up#000001", 0.2035, delivered=True)],
        [generated("up#000001", 0.2)],
        packet_bytes=PACKET_BYTES,
        duration_s=1.0,
    )
    path = tmp_path / "curve.parquet"

    sha256 = write_delivery_curve_parquet(rows, path)

    assert len(sha256) == 64
    assert read_delivery_curve_parquet(path) == rows
    assert (
        delivery_curve_uri(sha256)
        == f"objects/{DELIVERY_CURVE_CATEGORY}/{sha256[:2]}/{sha256}.parquet"
    )
    table = pyarrow.parquet.read_table(path)
    assert table.column_names == list(COLUMNS)
    assert table.num_rows == 1


def test_the_csv_names_its_columns_and_writes_one_row_a_second() -> None:
    rows = delivery_curve(
        [record("up#000001", 0.2035, delivered=True)],
        [generated("up#000001", 0.2)],
        packet_bytes=PACKET_BYTES,
        duration_s=2.0,
    )

    lines = delivery_curve_csv(rows).splitlines()

    assert lines[0] == ",".join(COLUMNS)
    assert lines[1] == "0,0.0,1,1,0,0.0000,128,1024.0,3.500"
    assert lines[2] == "1,1.0,0,0,0,,0,0.0,"


def test_the_markdown_shows_the_seconds_in_which_anything_was_offered() -> None:
    """A person reads the seconds in which the flows offered packets; the seconds of an empty
    sky are in the table of the store and not on the page."""
    rows = delivery_curve(
        [record("up#000001", 0.2035, delivered=True)],
        [generated("up#000001", 0.2)],
        packet_bytes=PACKET_BYTES,
        duration_s=2.0,
    )

    lines = delivery_curve_markdown(rows).splitlines()

    assert lines[0] == "| " + " | ".join(COLUMNS) + " |"
    assert len(lines) == 3  # the header, its rule, and the one second with traffic
    assert lines[2].startswith("| 0 | 0.0 | 1 | 1 | 0 |")
    assert delivery_curve_markdown(rows, every_second=True).count("\n") == 4


def test_a_run_over_a_constellation_archives_its_curve_and_a_run_on_the_ground_does_not(
    tmp_path: Path,
) -> None:
    """The runner archives the curve beside the traces of a run that names a ``Constellation``
    and of no other run. What it archived is what the run's stored traces give when the curve is
    computed from them again."""
    over_a_constellation = park_link_scenario()
    with SqliteArtifactStore(tmp_path / "authority") as store:
        store.save_build_plan(compile_satellite_plan(over_a_constellation))
        archived_manifest = run_simulation(
            compile_satellite_plan(over_a_constellation), ReferenceDiscreteEventAdapter(), store
        )
        on_the_ground = park_link_scenario(with_constellation=False)
        store.save_build_plan(compile_satellite_plan(on_the_ground))
        ground_manifest = run_simulation(
            compile_satellite_plan(on_the_ground), ReferenceDiscreteEventAdapter(), store
        )
        checksums = archived_manifest.artifact_checksums
        archived = read_delivery_curve_parquet(
            store.verify_file_sha256(
                delivery_curve_uri(checksums[DELIVERY_CURVE_CATEGORY]),
                checksums[DELIVERY_CURVE_CATEGORY],
            )
        )
        records = read_packet_trace_parquet(
            store.verify_file_sha256(
                packet_trace_uri(checksums[PACKET_TRACE_CATEGORY]),
                checksums[PACKET_TRACE_CATEGORY],
            )
        )
        events = read_event_trace_parquet(
            store.verify_file_sha256(
                trace_uri(EVENT_TRACE_CATEGORY, checksums[EVENT_TRACE_CATEGORY]),
                checksums[EVENT_TRACE_CATEGORY],
            )
        )

    assert set(archived_manifest.artifact_checksums) == {
        PACKET_TRACE_CATEGORY,
        EVENT_TRACE_CATEGORY,
        DELIVERY_CURVE_CATEGORY,
    }
    assert set(ground_manifest.artifact_checksums) == {PACKET_TRACE_CATEGORY, EVENT_TRACE_CATEGORY}
    assert archived == delivery_curve(
        records, events, packet_bytes={"f": 64}, duration_s=over_a_constellation.duration_s
    )
    assert sum(row.packets_delivered for row in archived) == (
        archived_manifest.metrics_summary.total_e2e_packets_delivered
    )
