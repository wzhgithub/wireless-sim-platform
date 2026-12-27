"""The routing over the ``Inter-Satellite Link`` s (ADR-0015, "Inter-satellite links and their
routing"; Q44, Q45; the convention of the record's fourth round).

The rule is the constellation's and never a ``Control Policy Plugin``'s. From the ephemerides alone
each satellite's next hop towards each ``Feeder Station`` is the first link of the best path over
the grid at that instant — the fewest hops, and among equal counts the least delay, as the owner
chose — with a tie broken by the identifiers along the path, so that the same ephemerides give the
same route whatever order the nodes were declared in. The rule is read again at a cadence the
scenario names, a second by default, and the table it gives is the run's own state: two runs with
one seed give the same results, and a run resumed from a checkpoint goes on from the table it had.

Everything here is read from what a run records — its packet records, hop by hop, and the
``satellite_route`` events it traces at each update of the rule — and never from the engine's
insides.
"""

from __future__ import annotations

from typing import Any

import pytest

from wsim.contracts import ControlScope, FailureReasonCode
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

from .regen_support import grid_constellation, grid_scenario
from .test_satellite_node import compile_satellite_plan

ROUTE_EVENT = "satellite_route"
SIGNAL_ARRIVED = "signal_arrived"
#: The ranges between the neighbours of the grid of the tests, in metres, read from the ephemerides
#: at the start of the run: across one plane at the park's latitude, along the plane, and from the
#: park to the satellite three planes away that feeds its station.
ACROSS_M = 522_888.0
ALONG_M = 1_969_922.0
PARK_TO_THE_FEEDER_M = 1_599_000.0
PARK_TO_THE_SATELLITE_M = 550_000.0


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


def records_of(adapter: ReferenceDiscreteEventAdapter) -> tuple[Any, ...]:
    return adapter.collect_results().packet_records


def paths_of(adapter: ReferenceDiscreteEventAdapter) -> dict[str, list[tuple[str, str]]]:
    """For each packet, the hops its records name, in the order it made them."""
    by_packet: dict[str, list[tuple[str, str]]] = {}
    for record in records_of(adapter):
        if record.lineage.flow_id == "uplink":
            by_packet.setdefault(record.lineage.flow_packet_id, []).append(
                (record.src_node_id, record.dst_node_id)
            )
    return by_packet


def routes_at(adapter: ReferenceDiscreteEventAdapter, at_s: float) -> dict[str, dict[str, Any]]:
    """What the rule gave each satellite at the update at ``at_s``, by satellite."""
    return {
        event.target_id.removeprefix("node:"): event.payload
        for event in events_of(adapter, ROUTE_EVENT)
        if event.sim_time_s == pytest.approx(at_s)
    }


THREE_HOPS = ("sat-00", "sat-10", "sat-20", "sat-30")
#: The chain of four satellites across the planes, each fed from the far end alone.
CHAIN = {
    "sat-00": (0, 0),
    "sat-10": (1, 0),
    "sat-20": (2, 0),
    "sat-30": (3, 0),
}
CHAIN_LINKS = tuple(zip(THREE_HOPS, THREE_HOPS[1:], strict=False))


def three_hop_scenario(*, routing_interval_s: float | None = None) -> Any:
    return grid_scenario(
        grid_constellation(),
        satellites=CHAIN,
        isl=CHAIN_LINKS,
        fed_by=("sat-30",),
        serving="sat-00",
        routing_interval_s=routing_interval_s,
    )


# ---------------------------------------------------------------------------
# The path a packet takes, hop by hop
# ---------------------------------------------------------------------------


def test_a_packet_travels_the_grid_hop_by_hop_and_is_judged_on_each_leg() -> None:
    """The terminal's satellite has no ``Feeder Link`` of its own: the station is fed from the
    satellite three planes away. The packet is judged at each satellite it reaches and sent on over
    the ``Inter-Satellite Link`` s — three of them — and then down the ``Feeder Link`` to the
    station, where the last leg is judged and the packet is delivered. The delay of each leg is the
    range between its ends over the speed of light, so the five arrivals of a packet are dated by
    the five legs of its path."""
    run = ReferenceDiscreteEventAdapter()
    run.prepare(
        compile_satellite_plan(three_hop_scenario(), constellation=grid_constellation()), {}, 42
    )
    run.step_until(0.3)

    paths = paths_of(run)
    assert paths
    expected = [
        ("ue", "sat-00"),
        ("sat-00", "sat-10"),
        ("sat-10", "sat-20"),
        ("sat-20", "sat-30"),
        ("sat-30", "gw"),
    ]
    delivered = {
        record.lineage.flow_packet_id for record in records_of(run) if record.delivered_e2e
    }
    assert delivered
    for packet_id in delivered:
        assert paths[packet_id] == expected, packet_id
    # Every hop of every delivered packet was judged: none was refused, none was lost.
    hops = [record for record in records_of(run) if record.lineage.flow_packet_id in delivered]
    assert all(record.delivered_hop and record.failure_reason is None for record in hops)
    assert all(record.effective_sinr_db is not None for record in hops)
    assert len(hops) == 5 * len(delivered)

    arrivals: dict[str, list[float]] = {}
    for event in events_of(run, SIGNAL_ARRIVED):
        if event.payload["flow_packet_id"] in delivered:
            arrivals.setdefault(event.payload["flow_packet_id"], []).append(
                event.payload["delay_s"]
            )
    legs = [
        PARK_TO_THE_SATELLITE_M / SPEED_OF_LIGHT_MPS,
        ACROSS_M / SPEED_OF_LIGHT_MPS,
        ACROSS_M / SPEED_OF_LIGHT_MPS,
        ACROSS_M / SPEED_OF_LIGHT_MPS,
        PARK_TO_THE_FEEDER_M / SPEED_OF_LIGHT_MPS,
    ]
    for packet_id in delivered:
        assert arrivals[packet_id] == pytest.approx(legs, rel=2e-2), packet_id


def test_over_a_transparent_payload_the_same_links_give_the_terminal_nothing() -> None:
    """A ``Transparent Payload`` carries a packet straight down to the ground: the satellite serving
    the terminal has no ``Feeder Link``, and no ``Inter-Satellite Link`` can carry the packet on for
    it. Nothing is delivered, and every packet is ``NO_ROUTE`` at the terminal."""
    sky = grid_constellation(with_a_regenerative_payload=False)
    spec = grid_scenario(sky, satellites=CHAIN, isl=(), fed_by=("sat-30",), serving="sat-00")

    run = ReferenceDiscreteEventAdapter()
    run.prepare(compile_satellite_plan(spec, constellation=sky), {}, 42)
    run.step_until(0.3)

    records = records_of(run)
    assert records
    assert not [record for record in records if record.delivered_e2e]
    assert {record.failure_reason for record in records} == {FailureReasonCode.NO_ROUTE}


# ---------------------------------------------------------------------------
# A link cut
# ---------------------------------------------------------------------------


def test_when_a_link_is_cut_the_traffic_takes_another_way_at_the_next_update() -> None:
    """With a second way round the grid declared, the rule takes the shorter way while it stands.
    A fault cuts one of its links; from the next update of the rule the packets go by the other
    way, five hops instead of three, and are delivered all the same."""
    satellites = {**CHAIN, "sat-11": (1, 1), "sat-21": (2, 1)}
    links = (
        *CHAIN_LINKS,
        ("sat-10", "sat-11"),
        ("sat-11", "sat-21"),
        ("sat-21", "sat-20"),
    )
    spec = grid_scenario(
        grid_constellation(),
        satellites=satellites,
        isl=links,
        fed_by=("sat-30",),
        serving="sat-00",
        routing_interval_s=0.1,
    )
    # The fault takes the link between sat-10 and sat-20 — both of its directions — out of service
    # from 0.15 s.
    from test_engine_and_golden_phy.support import fault

    spec = spec.model_copy(
        update={
            "faults": {
                "cut": fault(
                    "cut",
                    ControlScope(node_ids=("sat-10", "sat-20")),
                    "fault.link_outage.v1",
                    start_s=0.15,
                )
            }
        }
    )
    run = ReferenceDiscreteEventAdapter()
    run.prepare(compile_satellite_plan(spec, constellation=grid_constellation()), {}, 42)
    run.step_until(0.6)

    before = routes_at(run, 0.1)["sat-00"]
    after = routes_at(run, 0.2)["sat-00"]
    assert (before["next_hop_node_id"], before["hops"]) == ("sat-10", 3)
    assert (after["next_hop_node_id"], after["hops"]) == ("sat-10", 5)
    assert after["delay_s"] > before["delay_s"]

    short_way = [("sat-00", "sat-10"), ("sat-10", "sat-20"), ("sat-20", "sat-30"), ("sat-30", "gw")]
    long_way = [
        ("sat-00", "sat-10"),
        ("sat-10", "sat-11"),
        ("sat-11", "sat-21"),
        ("sat-21", "sat-20"),
        ("sat-20", "sat-30"),
        ("sat-30", "gw"),
    ]
    paths = {
        packet_id: hops for packet_id, hops in paths_of(run).items() if ("sat-30", "gw") in hops
    }
    took = {tuple(hops[1:]) for hops in paths.values()}
    assert took == {tuple(short_way), tuple(long_way)}
    # The short way was taken until the cut, and only the long way after the rule's next update.
    # Between the two the link stands in the table but not in the sky: a packet waiting to go over
    # it is refused at its departure, and not sent into the dark.
    over_the_cut = [
        record
        for record in records_of(run)
        if (record.src_node_id, record.dst_node_id) == ("sat-10", "sat-20")
    ]
    sent = [record for record in over_the_cut if record.delivered_hop]
    refused = [record for record in over_the_cut if record.failure_reason is not None]
    assert sent and all(record.sim_time_s < 0.15 for record in sent)
    assert refused and all(0.15 <= record.sim_time_s < 0.2 for record in refused)
    assert {record.failure_reason for record in refused} == {FailureReasonCode.LINK_OUTAGE}
    the_other_way = [
        record
        for record in records_of(run)
        if (record.src_node_id, record.dst_node_id) == ("sat-10", "sat-11")
    ]
    assert the_other_way and all(record.sim_time_s > 0.2 for record in the_other_way)


# ---------------------------------------------------------------------------
# The rule: the fewest hops, then the least delay, then the identifier
# ---------------------------------------------------------------------------


def test_among_routes_of_equal_hops_the_rule_takes_the_one_of_least_delay() -> None:
    """From the satellite two planes and one place along, three routes of three hops reach the
    station's satellite: along its own plane and then across, across and then along, or across
    twice and then along. The links across the planes are the shorter, at that latitude, and the
    third route is the quickest: the rule's next hop from it is the satellite across the plane,
    not the one along it."""
    satellites = {
        "a": (0, 0),
        "b": (0, 1),
        "c": (1, 0),
        "d": (1, 1),
        "e": (2, 0),
        "f": (2, 1),
    }
    spec = grid_scenario(
        grid_constellation(),
        satellites=satellites,
        isl=(
            ("a", "b"),
            ("a", "c"),
            ("c", "d"),
            ("c", "e"),
            ("b", "d"),
            ("d", "f"),
            ("e", "f"),
        ),
        fed_by=("a",),
        serving="a",
        routing_interval_s=0.1,
    )
    run = ReferenceDiscreteEventAdapter()
    run.prepare(compile_satellite_plan(spec, constellation=grid_constellation()), {}, 42)
    run.step_until(0.1)

    routes = routes_at(run, 0.1)
    # The fewest hops come first: one hop from b down to a, over three that would be no shorter.
    assert (routes["b"]["next_hop_node_id"], routes["b"]["hops"]) == ("a", 1)
    assert (routes["f"]["next_hop_node_id"], routes["f"]["hops"]) == ("d", 3)
    assert (routes["d"]["next_hop_node_id"], routes["d"]["hops"]) == ("b", 2)
    assert (routes["b"]["next_hop_node_id"], routes["b"]["hops"]) == ("a", 1)
    assert (routes["e"]["next_hop_node_id"], routes["e"]["hops"]) == ("c", 2)
    assert (routes["a"]["next_hop_node_id"], routes["a"]["hops"]) == ("gw", 0)
    assert routes["a"]["delay_s"] == pytest.approx(
        PARK_TO_THE_SATELLITE_M / SPEED_OF_LIGHT_MPS, rel=1e-3
    )


def test_a_tie_is_broken_by_identifier_whatever_order_the_nodes_were_declared_in() -> None:
    """A ring of one plane: from the satellite opposite the station's the two ways round are
    eleven hops of the same length each. The rule takes the one through the satellite whose id
    comes first, and gives the same table whether the scenario declares its satellites from the
    station's round or from the far one."""
    sky = grid_constellation(satellites_per_plane=22, plane_count=1)
    ring = tuple(f"sat-{index:02d}" for index in range(22))
    satellites = {node_id: (0, index) for index, node_id in enumerate(ring)}
    links = tuple(zip(ring, ring[1:], strict=False))

    def declared(order: tuple[str, ...]) -> dict[str, Any]:
        return {node_id: satellites[node_id] for node_id in order}

    from_station = grid_scenario(
        sky,
        satellites=declared(ring),
        isl=links,
        fed_by=("sat-00",),
        serving="sat-00",
        routing_interval_s=0.1,
    )
    from_far = grid_scenario(
        sky,
        satellites=declared(tuple(reversed(ring))),
        isl=links,
        fed_by=("sat-00",),
        serving="sat-00",
        routing_interval_s=0.1,
    )
    runs = []
    for spec in (from_station, from_far):
        run = ReferenceDiscreteEventAdapter()
        run.prepare(compile_satellite_plan(spec, constellation=sky), {}, 42)
        run.step_until(0.1)
        runs.append(run)

    for run in runs:
        far = routes_at(run, 0.1)["sat-11"]
        assert (far["next_hop_node_id"], far["hops"]) == ("sat-10", 11)
        assert routes_at(run, 0.1)["sat-12"]["next_hop_node_id"] == "sat-11"
    assert [event.payload for event in events_of(runs[0], ROUTE_EVENT)] == [
        event.payload for event in events_of(runs[1], ROUTE_EVENT)
    ]


# ---------------------------------------------------------------------------
# The run's own state
# ---------------------------------------------------------------------------


def test_two_runs_with_one_seed_give_the_same_results(tmp_path: Any) -> None:
    """The same scenario and the same seed, run twice: the same records, the same events, the same
    routes — and a run resumed from a checkpoint goes on as one never interrupted."""
    plan = compile_satellite_plan(
        three_hop_scenario(routing_interval_s=0.1), constellation=grid_constellation()
    )

    def run_whole() -> ReferenceDiscreteEventAdapter:
        run = ReferenceDiscreteEventAdapter()
        run.prepare(plan, {}, 42)
        run.step_until(0.35)
        return run

    first, again = run_whole(), run_whole()
    assert records_of(again) == records_of(first)
    assert again.collect_trace_events() == first.collect_trace_events()
    assert again.collect_results().terminal_service == first.collect_results().terminal_service

    cut = ReferenceDiscreteEventAdapter()
    cut.prepare(plan, {}, 42)
    cut.step_until(0.25)
    checkpoint = tmp_path / "checkpoint.bin"
    _now, digest = cut.save_checkpoint(checkpoint)
    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(checkpoint, digest)
    resumed.prepare(plan, {}, 42)
    resumed.step_until(0.35)
    whole = run_whole()
    # What the run made up to the checkpoint is counted, not carried; from there on its records
    # and its events are those of a run that never stopped.
    assert list(records_of(resumed)) == [
        record for record in records_of(whole) if record.sim_time_s > 0.25
    ]
    assert list(resumed.collect_trace_events()) == [
        event for event in whole.collect_trace_events() if event.sim_time_s > 0.25
    ]


def test_the_rule_is_read_again_at_the_cadence_the_scenario_names_and_at_no_other_time() -> None:
    """With the cadence at a tenth of a second the rule is traced at every tenth; with none named,
    once a second. The coupling is refreshed ten times a second in both, and is not the rule."""
    quick = ReferenceDiscreteEventAdapter()
    quick.prepare(
        compile_satellite_plan(
            three_hop_scenario(routing_interval_s=0.1), constellation=grid_constellation()
        ),
        {},
        42,
    )
    quick.step_until(0.35)
    default = ReferenceDiscreteEventAdapter()
    default.prepare(
        compile_satellite_plan(three_hop_scenario(), constellation=grid_constellation()), {}, 42
    )
    default.step_until(1.05)

    quick_times = sorted({round(event.sim_time_s, 9) for event in events_of(quick, ROUTE_EVENT)})
    default_times = sorted(
        {round(event.sim_time_s, 9) for event in events_of(default, ROUTE_EVENT)}
    )
    assert quick_times == [0.1, 0.2, 0.3]
    assert default_times == [1.0]
