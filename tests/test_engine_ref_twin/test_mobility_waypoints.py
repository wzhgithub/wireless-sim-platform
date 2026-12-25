"""``mob.waypoints.v1``: a route through corners, travelled at a constant speed (seams S1 and S2).

Where a node is and how it moves is read from the engine's view of it (``SimViewSnapshot.extra``)
at the virtual time the engine has settled, and checked against the route by hand.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, value_of

from .support import SHORT_PACKET_BYTES, access_profile, drive, prepared, view_of

ORIGIN = (100.0, 200.0, 1.5)
L_SHAPE = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [10.0, 10.0, 0.0]]
STILL = [0.0, 0.0, 0.0]


def route(**params: Any) -> Any:
    """A node profile following a waypoint route with the short TDMA frame."""
    return access_profile("walker", mobility="mob.waypoints.v1", mobility_params=params)


def walker(*instants: float, **params: Any) -> list[tuple[list[float], list[float]]]:
    """``(position_m, velocity_mps)`` the engine reports for a routed node at each instant."""
    builder = ScenarioBuilder("waypoints", duration_s=max(instants, default=1.0) + 0.5)
    builder.with_profiles(route(**params))
    builder.with_node("a", "walker", position=ORIGIN)
    adapter = prepared(builder.build())
    reported = []
    for instant in instants:
        drive(adapter, instant)
        extra = view_of(adapter, "a").extra
        reported.append(
            (
                [extra["position_m"][axis] - ORIGIN[axis] for axis in range(3)],
                list(extra["velocity_mps"]),
            )
        )
    return reported


def at(position: tuple[float, ...], velocity: tuple[float, ...]) -> tuple[list[float], list[float]]:
    """A reading relative to the node's own position: the route's offset and its velocity."""
    return [float(item) for item in position], [float(item) for item in velocity]


def test_an_open_route_goes_corner_to_corner_and_holds_at_the_last_one() -> None:
    readings = walker(0.0, 1.0, 2.0, 3.0, 4.0, 9.0, waypoints_m=L_SHAPE, speed_mps=5.0)

    assert readings == [
        at((0.0, 0.0, 0.0), (5.0, 0.0, 0.0)),  # setting out along the first leg
        at((5.0, 0.0, 0.0), (5.0, 0.0, 0.0)),
        at((10.0, 0.0, 0.0), (0.0, 5.0, 0.0)),  # at the corner it turns, without stopping
        at((10.0, 5.0, 0.0), (0.0, 5.0, 0.0)),
        at((10.0, 10.0, 0.0), (0.0, 0.0, 0.0)),  # the last corner: it stays from here on
        at((10.0, 10.0, 0.0), (0.0, 0.0, 0.0)),
    ]


def test_a_route_is_relative_to_the_position_of_each_node_that_follows_it() -> None:
    builder = ScenarioBuilder("shared-route", duration_s=1.5)
    builder.with_profiles(route(waypoints_m=L_SHAPE, speed_mps=5.0))
    builder.with_node("a", "walker", position=ORIGIN)
    builder.with_node("b", "walker", position=(0.0, 0.0, 30.0))
    adapter = prepared(builder.build())

    drive(adapter, 1.0)

    assert view_of(adapter, "a").extra["position_m"] == pytest.approx([105.0, 200.0, 1.5])
    assert view_of(adapter, "b").extra["position_m"] == pytest.approx([5.0, 0.0, 30.0])


def test_a_closed_loop_returns_to_its_first_corner_and_goes_round_again() -> None:
    diagonal = 200.0**0.5
    lap = (10.0 + 10.0 + diagonal) / 5.0  # 6.83 s at 5 m/s
    readings = walker(
        0.0,
        lap / 2.0,
        lap - 1e-6,
        lap,
        lap + 1.0,
        waypoints_m=L_SHAPE,
        speed_mps=5.0,
        closed_loop=True,
    )

    start, halfway, just_before, again, later = readings
    assert start == at((0.0, 0.0, 0.0), (5.0, 0.0, 0.0))  # moving from the first instant
    # Halfway round the node is on the second leg, heading north.
    assert halfway[0] == pytest.approx([10.0, 5.0 * (lap / 2.0 - 2.0), 0.0])
    assert halfway[1] == [0.0, 5.0, 0.0]
    # The loop wraps seamlessly: an instant before the lap ends the node is a hair from the start,
    # still on the diagonal; a lap later it is exactly where and as it was at the start.
    assert just_before[0] == pytest.approx([5e-6 / diagonal] * 2 + [0.0], abs=1e-4)
    assert again == start
    assert later == at((5.0, 0.0, 0.0), (5.0, 0.0, 0.0))


def test_the_node_stands_at_every_corner_for_the_dwell_time() -> None:
    readings = walker(
        0.0,
        1.0,
        2.0,
        3.0,
        4.5,
        waypoints_m=[[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
        speed_mps=5.0,
        dwell_s=1.5,
    )

    assert readings == [
        at((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),  # the first corner too
        at((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
        at((2.5, 0.0, 0.0), (5.0, 0.0, 0.0)),  # 0.5 s into the 2 s leg
        at((7.5, 0.0, 0.0), (5.0, 0.0, 0.0)),
        at((10.0, 0.0, 0.0), (0.0, 0.0, 0.0)),  # the last corner is the end of an open route
    ]


@pytest.mark.parametrize("closed_loop", [False, True])
def test_without_speed_the_node_stays_where_the_route_starts(closed_loop: bool) -> None:
    readings = walker(0.0, 3.0, 30.0, waypoints_m=L_SHAPE, speed_mps=0.0, closed_loop=closed_loop)

    assert readings == [at((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))] * 3


def test_a_route_whose_corners_coincide_still_stands() -> None:
    readings = walker(0.0, 2.0, waypoints_m=[[3.0, 4.0, 0.0]] * 3, speed_mps=5.0, closed_loop=True)

    assert readings == [at((3.0, 4.0, 0.0), (0.0, 0.0, 0.0))] * 2


def test_without_corners_the_node_holds_its_own_position() -> None:
    readings = walker(0.0, 4.0)

    assert readings == [at((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))] * 2


def test_speed_defaults_to_a_walking_pace() -> None:
    readings = walker(2.0, waypoints_m=[[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]])

    assert readings == [at((2.0, 0.0, 0.0), (1.0, 0.0, 0.0))]


def test_a_route_climbs_as_it_goes() -> None:
    readings = walker(0.5, waypoints_m=[[0.0, 0.0, 0.0], [3.0, 4.0, 12.0]], speed_mps=13.0)

    assert readings == [at((1.5, 2.0, 6.0), (3.0, 4.0, 12.0))]


def test_the_view_of_a_radio_interface_reports_where_its_node_is() -> None:
    builder = ScenarioBuilder("interface-view", duration_s=1.5)
    builder.with_profiles(route(waypoints_m=L_SHAPE, speed_mps=5.0))
    builder.with_node("a", "walker", position=ORIGIN)
    adapter = prepared(builder.build())

    drive(adapter, 1.0)
    view = adapter.snapshot_views(["iface:a:rf0"])["iface:a:rf0"]

    assert view.extra["position_m"] == pytest.approx([105.0, 200.0, 1.5])
    assert view.extra["velocity_mps"] == pytest.approx([5.0, 0.0, 0.0])


def test_a_node_that_moves_changes_the_loss_its_packets_are_received_with() -> None:
    """The route is physics: as the node walks away its packets arrive weaker, and the view of it
    says where it is at each step."""
    builder = ScenarioBuilder("walk-away", duration_s=4.0)
    builder.with_profiles(
        route(waypoints_m=[[0.0, 0.0, 0.0], [120.0, 0.0, 0.0]], speed_mps=30.0),
        access_profile("listener"),
    )
    builder.with_node("a", "walker", position=(20.0, 0.0, 1.5))
    builder.with_node("b", "listener", position=(0.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=10.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    adapter = prepared(builder.build())

    drive(adapter, 4.0)
    received = [
        record for record in adapter.collect_results().packet_records if record.delivered_hop
    ]
    early = [value_of(record, "rx_power_dbm") for record in received if record.sim_time_s < 1.0]
    late = [value_of(record, "rx_power_dbm") for record in received if record.sim_time_s > 3.0]

    assert early and late
    assert sum(early) / len(early) > sum(late) / len(late) + 10.0


def test_a_static_node_reports_no_velocity() -> None:
    builder = ScenarioBuilder("still", duration_s=0.5)
    builder.with_profiles(access_profile("still"))
    builder.with_node("a", "still", position=ORIGIN)
    adapter = prepared(builder.build())

    drive(adapter, 0.5)

    assert view_of(adapter, "a").extra["position_m"] == list(ORIGIN)
    assert view_of(adapter, "a").extra["velocity_mps"] == STILL
