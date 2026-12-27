"""A packet over a ``Regenerative Payload`` (ADR-0015, "Two payloads" and "Inter-satellite links
and their routing"; Q28, Q45).

A satellite of a constellation whose payload is regenerative carries the ``Base Station`` on
board. It is the end of the ``Service Link`` for what the stack does there: a packet sent up to it
is judged once, where it arrives, and the satellite hands it on to its next leg, where it is
judged again — over its ``Feeder Link`` when a ``Feeder Station`` is in its sight, and otherwise
over the ``Inter-Satellite Link`` s by the rule of the constellation
(:mod:`tests.test_satellite.test_satellite_routing`). Each leg carries its own delay of
propagation, so the delay of the path is the sum of the legs'. A satellite that reaches no
``Feeder Station`` carries nothing for its terminals. A scenario over a ``Transparent Payload``
is unchanged: the same links and the same traffic are judged once, at the ground.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pytest

from wsim.contracts import FailureReasonCode, LinkRole, NodeRole
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

from .regen_support import regen_bent_pipe_scenario, regenerative
from .support import TEST_CONSTELLATION_REF, orbiting_constellation
from .test_satellite_node import prepared

SIGNAL_ARRIVED = "signal_arrived"
ADJUDICATED = "packet_adjudicated"
GENERATED = "packet_generated"
#: The airtime of a 64-byte packet at MCS 0.
AIRTIME_S = 0.000704
ALTITUDE_M = 550_000.0


def uplink_records(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        record
        for record in adapter.collect_results().packet_records
        if record.lineage.flow_id == "uplink"
    ]


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


def hops_by_packet(adapter: ReferenceDiscreteEventAdapter) -> dict[str, list[Any]]:
    by_packet: dict[str, list[Any]] = defaultdict(list)
    for record in uplink_records(adapter):
        by_packet[record.lineage.flow_packet_id].append(record)
    return dict(by_packet)


# ---------------------------------------------------------------------------
# Judged at the satellite, and again on the next leg
# ---------------------------------------------------------------------------


def test_a_packet_is_judged_at_the_satellite_and_again_on_its_next_leg() -> None:
    """The terminal's packet goes up over the ``Service Link`` and is judged where it arrives, at
    the satellite: one record, with the signal and the noise it had there. The satellite then sends
    it down over its ``Feeder Link``, where it is judged again: a second record, which delivers the
    packet end to end. Over a ``Transparent Payload`` the same packet has one record, at the
    station, and nothing is judged at the satellite."""
    regenerative_run = prepared(
        regen_bent_pipe_scenario(), constellation=regenerative(orbiting_constellation())
    )
    transparent_run = prepared(regen_bent_pipe_scenario())
    regenerative_run.step_until(0.1)
    transparent_run.step_until(0.1)

    by_packet = hops_by_packet(regenerative_run)
    assert by_packet
    for packet_id, hops in by_packet.items():
        assert [(hop.src_node_id, hop.dst_node_id) for hop in hops] == [
            ("ue", "sat-1"),
            ("sat-1", "gw"),
        ], packet_id
        first, second = hops
        assert first.delivered_hop and not first.delivered_e2e
        assert second.delivered_hop and second.delivered_e2e
        assert first.failure_reason is None and second.failure_reason is None
        # Each leg was judged, each with a signal of its own: the first at the satellite by the
        # gain of its beam, the second at the station from the satellite's own radio.
        assert first.effective_sinr_db is not None and second.effective_sinr_db is not None
        assert first.rx_power_dbm is not None and second.rx_power_dbm is not None
        assert first.sim_time_s < second.sim_time_s

    judged = [event.target_id for event in events_of(regenerative_run, ADJUDICATED)]
    assert judged.count("iface:sat-1:service") == len(by_packet)
    assert judged.count("iface:gw:rf0") == len(by_packet)

    # The Transparent Payload: one record a packet, at the station, judged there.
    transparent = uplink_records(transparent_run)
    assert len(transparent) == len(by_packet)
    assert {record.dst_node_id for record in transparent} == {"gw"}
    assert all(record.delivered_e2e for record in transparent)
    assert not [
        event
        for event in events_of(transparent_run, ADJUDICATED)
        if event.target_id == "iface:sat-1:service"
    ]


def test_the_delay_of_the_path_is_the_sum_of_the_legs() -> None:
    """Each leg carries the range between its two ends over the speed of light, read at its own
    departure: the signal of the first leg arrives at the satellite one slant range later, and that
    of the second leaves only once the first has been judged and reaches the station another slant
    range later. A packet's delay from generation to delivery is the two airtimes and the two
    legs at the least, and the two legs are the satellite's altitude over the park twice."""
    run = prepared(regen_bent_pipe_scenario(), constellation=regenerative(orbiting_constellation()))
    run.step_until(0.1)

    arrivals: dict[str, list[float]] = defaultdict(list)
    for event in events_of(run, SIGNAL_ARRIVED):
        arrivals[event.payload["flow_packet_id"]].append(event.payload["delay_s"])
    generated = {
        event.payload["flow_packet_id"]: event.sim_time_s
        for event in events_of(run, GENERATED)
        if event.target_id == "node:ue"
    }
    delivered = {
        record.lineage.flow_packet_id: record.sim_time_s
        for record in uplink_records(run)
        if record.delivered_e2e
    }
    assert delivered
    one_leg_s = ALTITUDE_M / SPEED_OF_LIGHT_MPS
    for packet_id, delivered_at_s in delivered.items():
        legs = arrivals[packet_id]
        assert legs == pytest.approx([one_leg_s, one_leg_s], rel=1e-3)
        assert delivered_at_s - generated[packet_id] >= sum(legs) + 2 * AIRTIME_S - 1e-9


def test_a_flow_may_end_at_a_regenerative_satellite_and_may_not_over_a_transparent_one() -> None:
    """The satellite carries the ``Base Station``: a flow that ends at it is delivered there, over
    the ``Service Link``, where it is judged. Over a ``Transparent Payload``, which carries none,
    the same flow is ``NO_ROUTE``."""
    from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

    from .support import NARROW_SERVICE_BAND, NTN_PROPAGATION, satellite_node

    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("to-the-satellite", duration_s=0.1)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        profile(
            "terminal",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                NARROW_SERVICE_BAND,
                tx_power_dbm=30.0,
                stack_params={**slot, "tx_slots": [0]},
            ),
        ),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", NARROW_SERVICE_BAND, tx_power_dbm=30.0),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    builder.with_flow("uplink", "ue", "sat-1", rate_pps=10.0, packet_size_bytes=64, mcs=0)
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})

    regenerative_run = prepared(spec, constellation=regenerative(orbiting_constellation()))
    transparent_run = prepared(spec)
    regenerative_run.step_until(0.1)
    transparent_run.step_until(0.1)

    records = uplink_records(regenerative_run)
    assert records and all(record.delivered_e2e for record in records)
    assert {record.dst_node_id for record in records} == {"sat-1"}
    assert {record.failure_reason for record in uplink_records(transparent_run)} == {
        FailureReasonCode.NO_ROUTE
    }


# ---------------------------------------------------------------------------
# What a satellite without a station carries
# ---------------------------------------------------------------------------


def test_the_feeder_link_of_a_regenerative_satellite_needs_only_the_station_in_sight() -> None:
    """A ``Regenerative Payload`` hands a packet on over a radio of its own, aimed at the station:
    the station has to stand at or above the constellation's minimum elevation as the satellite
    sees it, and not inside the pattern of its beams, which serve the ground and are a few
    kilometres across. A station 300 km from the park is in no beam of the satellite over the
    park; its packets are delivered all the same. The same station under a ``Transparent Payload``,
    whose feeder transmission is radiated through the beams, gets nothing."""
    far = regen_bent_pipe_scenario(station_position_m=(0.0, -300_000.0, 20.0))
    regenerative_run = prepared(far, constellation=regenerative(orbiting_constellation()))
    transparent_run = prepared(far)
    regenerative_run.step_until(0.1)
    transparent_run.step_until(0.1)

    delivered = [record for record in uplink_records(regenerative_run) if record.delivered_e2e]
    assert delivered and {record.dst_node_id for record in delivered} == {"gw"}
    assert not [record for record in uplink_records(transparent_run) if record.delivered_e2e]


def test_a_satellite_that_reaches_no_feeder_station_carries_nothing_for_its_terminals() -> None:
    """The station stands 2,500 km from the park: the satellite over the park, which serves the
    terminal, does not reach it — its ``Feeder Link`` does not stand and it has no ``Inter-Satellite
    Link`` to carry the packet on by. Every packet the terminal offers is refused before the air
    with ``LINK_OUTAGE``, nothing is judged anywhere, and the terminal's view says of its satellite
    that it reaches no station."""
    far = regen_bent_pipe_scenario(station_position_m=(0.0, -2_500_000.0, 20.0))
    run = prepared(far, constellation=regenerative(orbiting_constellation()))
    run.step_until(0.1)

    records = uplink_records(run)
    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode.LINK_OUTAGE}
    assert all(record.rx_power_dbm is None for record in records)
    assert events_of(run, SIGNAL_ARRIVED) == []
    assert events_of(run, ADJUDICATED) == []

    view = run.snapshot_views(["node:ue"])["node:ue"].extra
    assert view["satellite_feeder_hops"] == {}
    assert view["satellite_route_delay_s"] == {}


def test_the_view_names_the_route_of_each_satellite_the_terminal_is_linked_to() -> None:
    """The terminal's view carries the rule's route for its satellite: no hop over the grid, for a
    station is in the satellite's sight, and the delay of the leg down to it — the range over the
    speed of light."""
    run = prepared(regen_bent_pipe_scenario(), constellation=regenerative(orbiting_constellation()))
    run.step_until(0.01)

    view = run.snapshot_views(["node:ue"])["node:ue"].extra
    assert view["satellite_feeder_hops"] == {"sat-1": 0}
    assert view["satellite_route_delay_s"]["sat-1"] == pytest.approx(
        ALTITUDE_M / SPEED_OF_LIGHT_MPS, rel=1e-3
    )
