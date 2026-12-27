"""The ``Inter-Satellite Link`` s in the engine (ADR-0015, "Inter-satellite links and their
routing";
Q44; the convention of the record's fourth round).

A link stands only while its two satellites see each other — the Earth is not between them — and
lie within the range limit of the constellation. It is ideal: no fading, the delay of its range and
the free space loss of TR 38.811 in the band the constellation names, between the antenna the
constellation gives each end. It enters the ``Interference Coupling`` as the service links do: cut
by sight and by band, and never by the graph of ``Logical Link`` s (ADR-0004 stands) — a pair that
does not see each other is no pair, whatever its band and whatever joins it, and a pair in sight is
judged by the pruning rules like any other. A constellation that declares no link — a transparent
one — keeps its satellites out of one another's coupling, as before.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

from wsim.contracts import FailureReasonCode, NodeRole
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

from .regen_support import ISL_BAND, grid_constellation, isl_links, satellite_node
from .support import NTN_PROPAGATION, TEST_CONSTELLATION_REF
from .test_satellite_node import compile_satellite_plan, prepared

#: A radio for the links of a satellite that speaks loudly in every direction, so that a pair the
#: constellation's antenna does not join is still heard and judged by the rule of ``I/N``.
LOUD = {"max_gain_db": 30.0, "beamwidth_3db_deg": 170.0}
SIGNAL_ARRIVED = "signal_arrived"


def link_profile(loud: bool = False) -> Any:
    """A ``Satellite Node`` with one radio for its links, loud in every direction when ``loud``."""
    radio: dict[str, Any] = {"tx_power_dbm": 30.0}
    if loud:
        radio.update(antenna="ant.directional.v1", antenna_params=dict(LOUD))
    return profile(
        "satellite",
        NodeRole.SATELLITE,
        interface("isl", ISL_BAND, **radio),
        mobility="mob.orbit.v1",
    )


#: The range between two satellites of neighbouring planes at the park's latitude, in metres.
ACROSS_M = 522_888.0


def coupling_of(satellites: dict[str, tuple[int, int]], links: tuple[tuple[str, str], ...]) -> Any:
    """A world of the satellites named, each with a loud radio for its links and the links named
    declared between them, prepared and not run; the coupling is read at the start."""
    builder = ScenarioBuilder("links", duration_s=0.1)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        link_profile(loud=True),
    )
    for node_id, (plane_index, satellite_index) in satellites.items():
        builder.nodes[node_id] = satellite_node(node_id, plane_index, satellite_index)
    for first, second in links:
        for link in isl_links(first, second):
            builder.links[link.link_id] = link
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    return prepared(spec, constellation=grid_constellation())


def pairs(adapter: ReferenceDiscreteEventAdapter) -> set[tuple[str, str]]:
    return {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}


def test_a_link_couples_two_satellites_that_see_each_other_and_the_same_band() -> None:
    """Two satellites of neighbouring planes see each other and speak in one band: each hears the
    other's link radio, in both directions, and the pair is an edge of the coupling."""
    run = coupling_of({"a": (0, 0), "c": (1, 0)}, (("a", "c"),))

    assert pairs(run) == {
        ("iface:a:isl", "iface:c:isl"),
        ("iface:c:isl", "iface:a:isl"),
    }


def test_a_link_couples_no_pair_that_does_not_see_each_other() -> None:
    """A satellite on the far side of the orbit shares the band and has a link of its own declared
    with a neighbour of the first satellite; the Earth stands between it and the first, and no
    coupling joins them, in either direction. The link the Earth does not hide couples as before."""
    run = coupling_of({"a": (0, 0), "j": (0, 10), "k": (0, 11)}, (("j", "k"),))

    found = pairs(run)
    assert ("iface:a:isl", "iface:k:isl") not in found
    assert ("iface:k:isl", "iface:a:isl") not in found
    assert {("iface:j:isl", "iface:k:isl"), ("iface:k:isl", "iface:j:isl")} <= found


def test_the_coupling_of_two_satellites_is_not_decided_by_the_logical_links() -> None:
    """Two satellites in sight of one another that no declared link joins are still a pair the
    pruning rules judge: with radios loud enough their coupling stands, as it would with a link,
    and it is the sight and the band that say whether they are a pair at all (ADR-0004)."""
    # Each of the two has a link of its own with another satellite, so that each may transmit;
    # none joins the two.
    unjoined = coupling_of(
        {"a": (0, 0), "b": (0, 1), "c": (1, 0), "d": (1, 1)}, (("a", "b"), ("c", "d"))
    )
    joined = coupling_of(
        {"a": (0, 0), "b": (0, 1), "c": (1, 0), "d": (1, 1)}, (("a", "b"), ("c", "d"), ("a", "c"))
    )

    assert {
        ("iface:a:isl", "iface:c:isl"),
        ("iface:c:isl", "iface:a:isl"),
    } <= pairs(unjoined)

    # With a link declared, the antenna the constellation gives it stands at the receiving end in
    # place of the scenario's antenna; without one, the scenario's antenna speaks.
    def edge_of(world: Any, source: str, target: str) -> Any:
        return next(
            edge
            for edge in world.coupling_edges()
            if (edge.src_id, edge.dst_id) == (source, target)
        )

    links = grid_constellation().inter_satellite_links
    assert links is not None
    gain = links.antenna_gain_db
    assert edge_of(joined, "iface:a:isl", "iface:c:isl").rx_gain_db == gain
    assert edge_of(unjoined, "iface:a:isl", "iface:c:isl").rx_gain_db < gain


def test_without_declared_links_two_satellites_are_no_pair_in_the_coupling() -> None:
    """Two satellites of a transparent constellation see each other and share a band: they are no
    pair, as they were before the links were built — a transparent satellite enters the coupling
    only through a node on the ground."""
    builder = ScenarioBuilder("no-links", duration_s=0.1)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        link_profile(loud=True),
    )
    builder.nodes["a"] = satellite_node("a", 0, 0)
    builder.nodes["c"] = satellite_node("c", 1, 0)
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})

    run = prepared(spec, constellation=grid_constellation(with_a_regenerative_payload=False))

    assert pairs(run) == set()


# ---------------------------------------------------------------------------
# The channel of a link
# ---------------------------------------------------------------------------


def link_scenario(*, range_limit_km: float | None = None) -> Any:
    """One satellite sending a thousand packets a second to its neighbour over their link."""
    builder = ScenarioBuilder("link", duration_s=0.05)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        link_profile(),
    )
    builder.nodes["a"] = satellite_node("a", 0, 0)
    builder.nodes["c"] = satellite_node("c", 1, 0)
    for link in isl_links("a", "c"):
        builder.links[link.link_id] = link
    builder.with_flow("to-c", "a", "c", rate_pps=1000.0, packet_size_bytes=64, mcs=0)
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    changes: dict[str, Any] = {} if range_limit_km is None else {"range_limit_km": range_limit_km}
    return spec, grid_constellation(**changes)


def test_a_packet_over_a_link_is_judged_with_the_free_space_loss_and_the_delay_of_its_range() -> (
    None
):
    """The link is ideal: the packet is heard at the power the transmitter's power and the two
    antennas give it less the free space loss of TR 38.811 at the range between the two, and it
    arrives one range over the speed of light after it was sent."""
    spec, sky = link_scenario()
    run = ReferenceDiscreteEventAdapter()
    run.prepare(compile_satellite_plan(spec, constellation=sky), {}, 42)
    run.step_until(0.05)

    delivered = [record for record in run.collect_results().packet_records if record.delivered_e2e]
    assert delivered
    gain = sky.inter_satellite_links.antenna_gain_db if sky.inter_satellite_links else 0.0
    loss_db = 32.45 + 20.0 * math.log10(20.0) + 20.0 * math.log10(ACROSS_M)
    for record in delivered:
        assert record.src_node_id == "a" and record.dst_node_id == "c"
        assert record.rx_power_dbm == pytest.approx(30.0 + 2.0 * gain - loss_db, rel=1e-6)
    arrivals = [event for event in run.collect_trace_events() if event.event_kind == SIGNAL_ARRIVED]
    assert arrivals
    assert all(
        event.payload["delay_s"] == pytest.approx(ACROSS_M / SPEED_OF_LIGHT_MPS, rel=1e-3)
        for event in arrivals
    )


def test_a_link_beyond_the_range_limit_of_the_constellation_does_not_stand() -> None:
    """With the range limit of the constellation below the range between the two, the link does not
    stand though they see each other: the packets wait at the satellite and are refused at their
    departure with ``LINK_OUTAGE``, and nothing goes on the air."""
    spec, sky = link_scenario(range_limit_km=100.0)
    run = ReferenceDiscreteEventAdapter()
    run.prepare(compile_satellite_plan(spec, constellation=sky), {}, 42)
    run.step_until(0.05)

    records = run.collect_results().packet_records
    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode.LINK_OUTAGE}
    assert all(record.rx_power_dbm is None for record in records)
    assert not [event for event in run.collect_trace_events() if event.event_kind == SIGNAL_ARRIVED]
