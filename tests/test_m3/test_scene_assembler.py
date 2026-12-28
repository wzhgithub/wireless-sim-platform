"""M3-T02 — a ``Twin Scene Bundle`` assembled from a ``Twin Venue`` by a template.

Every test drives the real :func:`~wsim.scene_builders.scene_assembler.assemble_scene`, and the
scenes it makes are compiled by the real compiler, run on the real reference engine and kept in
the real ``TwinStore``. Nothing stands in for any of them.

The three places the scenes are made in are a park of 400 m by 300 m with nothing standing in it,
an office of 60 m by 40 m, and a corridor of 600 m by 60 m with a road along it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

import wsim.scene_builders.scene_assembler as assembler
from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    ControlScope,
    LinkRole,
    ModelSpecRef,
    NodeRole,
    SchemaValidationError,
    SemanticValidationError,
    SimulationRunOutput,
    SimViewSnapshot,
    SiteBoundaryConfig,
    TriggerKind,
    TriggerPolicy,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import TickBatchedControlBridge, read_packet_trace_parquet, run_simulation
from wsim.runtime.trace import trace_uri
from wsim.scene_builders import import_geojson_venue
from wsim.scene_builders.scene_assembler import (
    MAX_GATEWAYS,
    MAX_TERMINALS,
    SUPPORTED_TEMPLATES,
    assemble_scene,
)
from wsim.store import SeededRng, SqliteArtifactStore
from wsim.store.twin_store import TwinStore

Position = tuple[float, float, float]

POLICY = handover_a3_manifest()
POLICY_KEY = (POLICY.plugin_id, POLICY.version)

#: What each template makes in the place that suits it: its gateways, its terminals, the path-loss
#: exponent, the power gateways and terminals send with, and how far above the venue's floor a
#: gateway and a terminal stand.
EXPECTED = {
    "campus_grid": (4, 6, 3.0, 30.0, 20.0, (15.0, 1.5)),
    "indoor_office": (3, 4, 3.5, 20.0, 15.0, (3.0, 1.2)),
    "corridor_handover": (3, 2, 2.8, 27.0, 20.0, (15.0, 1.5)),
}


# -- places ----------------------------------------------------------------------------------------


def park(**changes: Any) -> TwinVenue:
    """A park of 400 m by 300 m, ninety metres high, with nothing standing in it and no route."""
    fields: dict[str, Any] = dict(
        venue_id="park",
        version="1.0.0",
        name="Park",
        kind=VenueKind.CAMPUS_3D,
        seed=7,
        bounds_m=(0.0, 400.0, 0.0, 300.0, 0.0, 90.0),
    )
    return TwinVenue(**{**fields, **changes})


def office(**changes: Any) -> TwinVenue:
    """An office floor of 60 m by 40 m, four metres high."""
    fields: dict[str, Any] = dict(
        venue_id="office",
        version="1.0.0",
        name="Office",
        kind=VenueKind.INDOOR_LAB,
        seed=1,
        bounds_m=(0.0, 60.0, 0.0, 40.0, 0.0, 4.0),
    )
    return TwinVenue(**{**fields, **changes})


def corridor(**changes: Any) -> TwinVenue:
    """A corridor of 600 m by 60 m with a road along its middle, walked at 40 m/s."""
    fields: dict[str, Any] = dict(
        venue_id="line",
        version="1.0.0",
        name="Line",
        kind=VenueKind.HIGH_SPEED_CORRIDOR,
        seed=3,
        bounds_m=(0.0, 600.0, 0.0, 60.0, 0.0, 20.0),
        routes=(
            VenueRoute(
                route_id="road",
                waypoints_m=((30.0, 30.0, 0.0), (570.0, 30.0, 0.0)),
                default_speed_mps=40.0,
            ),
        ),
    )
    return TwinVenue(**{**fields, **changes})


PLACES: Mapping[str, Callable[[], TwinVenue]] = {
    "campus_grid": park,
    "indoor_office": office,
    "corridor_handover": corridor,
}


def boundary(*locked: str) -> SiteBoundaryConfig:
    """The boundary of a ``Live Site`` that locks the nodes named."""
    return SiteBoundaryConfig(has_live_site=True, locked_node_ids=locked)


def road(
    route_id: str, *corners: Position, speed_mps: float = 1.0, closed: bool = False
) -> VenueRoute:
    return VenueRoute(
        route_id=route_id,
        waypoints_m=corners,
        closed_loop=closed,
        default_speed_mps=speed_mps,
    )


# -- readers of a scene ----------------------------------------------------------------------------


def assembled(venue: TwinVenue, template: str, **options: Any) -> TwinSceneBundle:
    """A scene of ``venue`` by ``template``, named as every scene of this file is, with
    ``options`` standing in for any other argument of :func:`assemble_scene`."""
    return assemble_scene(
        venue, **{"template": template, "bundle_id": "scene-1", "name": "A scene", **options}
    )


def role_of(bundle: TwinSceneBundle, node_id: str) -> NodeRole:
    return bundle.scenario.node_profiles[bundle.scenario.nodes[node_id].profile_id].role


def gateways(bundle: TwinSceneBundle) -> list[str]:
    return sorted(
        node for node in bundle.scenario.nodes if role_of(bundle, node) is NodeRole.GATEWAY
    )


def terminals(bundle: TwinSceneBundle) -> list[str]:
    return sorted(
        node for node in bundle.scenario.nodes if role_of(bundle, node) is NodeRole.TERMINAL
    )


def place_of(bundle: TwinSceneBundle, node_id: str) -> Position:
    position = bundle.scenario.nodes[node_id].position_m
    return (position[0], position[1], position[2])


def places_of(bundle: TwinSceneBundle, node_ids: Sequence[str]) -> list[Position]:
    return [place_of(bundle, node_id) for node_id in node_ids]


def rounded(places: Sequence[Position], digits: int = 6) -> list[Position]:
    """The places to a millionth of a metre: as exactly as two ways of writing a place agree."""
    return [(round(x, digits), round(y, digits), round(z, digits)) for x, y, z in places]


def corners_of(bundle: TwinSceneBundle, node_id: str) -> list[Position]:
    """The corners of the walk of ``node_id`` as the scenario writes them, each rounded."""
    waypoints: Any = mobility_of(bundle, node_id).params["waypoints_m"]
    return rounded([(corner[0], corner[1], corner[2]) for corner in waypoints])


def inside(venue: TwinVenue, position: Position) -> bool:
    min_x, max_x, min_y, max_y, min_z, max_z = venue.bounds_m
    lows, highs = (min_x, min_y, min_z), (max_x, max_y, max_z)
    return all(low <= value <= high for low, value, high in zip(lows, position, highs, strict=True))


def within_footprint(obstacle: VenueObstacle, x: float, y: float) -> bool:
    """Whether ``(x, y)`` lies within the ground an obstacle covers, its edge included."""
    if obstacle.shape == "polygon":
        corners = obstacle.footprint_m or ()
        crossings = 0
        for (ax, ay), (bx, by) in zip(corners, (*corners[1:], corners[0]), strict=True):
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                crossings += 1
        return crossings % 2 == 1
    centre_x, centre_y, _ = obstacle.position_m
    half_x, half_y = obstacle.size_m[0] / 2.0, obstacle.size_m[1] / 2.0
    assert obstacle.rotation_deg == (0.0, 0.0, 0.0)  # the obstacles of this file are not turned
    return abs(x - centre_x) <= half_x and abs(y - centre_y) <= half_y


def mobility_of(bundle: TwinSceneBundle, node_id: str) -> ModelSpecRef:
    return bundle.scenario.node_profiles[bundle.scenario.nodes[node_id].profile_id].mobility


# -- runs on the reference engine ------------------------------------------------------------------


def compiled(bundle: TwinSceneBundle) -> BuildPlan:
    return compile_scenario(
        bundle.scenario, reference_capability_manifest(), plugins={POLICY_KEY: POLICY}
    )


def driven(
    bundle: TwinSceneBundle, *, policy: bool, samples: Sequence[float] = ()
) -> tuple[
    list[dict[str, SimViewSnapshot]], SimulationRunOutput, list[tuple[str, str | None, str]]
]:
    """Run the scene on the reference engine to its end.

    With ``policy`` the engine is stepped to each instant the plan asks the handover policy to
    decide, and what the policy writes is handed to the engine, as the runner does it. The views
    of every node are taken at each instant in ``samples``. What comes back is those views, the
    run's output, and ``(terminal, from, to)`` for every ``Cell Handover``.
    """
    scenario = bundle.scenario
    plan = compiled(bundle)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, scenario.base_seed)
    views: list[dict[str, SimViewSnapshot]] = []
    targets = [f"node:{node_id}" for node_id in sorted(scenario.nodes)]
    bridge = (
        TickBatchedControlBridge(
            plan, {POLICY_KEY: POLICY}, plugins={POLICY_KEY: HandoverA3Policy()}
        )
        if policy
        else None
    )
    cursor = 0.0

    def decide(until_s: float) -> None:
        """Step the engine to each decision instant up to ``until_s`` and apply what is decided."""
        nonlocal cursor
        if bridge is None:
            return
        while (instant := bridge.next_decision_time(cursor, scenario.duration_s)) is not None:
            if instant > until_s:
                return
            adapter.step_until(instant)
            for commit in bridge.execute_decision_point(instant, adapter):
                adapter.apply_knob_commit(commit)
            cursor = instant

    try:
        for index, at_s in enumerate((*samples, scenario.duration_s)):
            decide(at_s)
            adapter.step_until(at_s)
            if index < len(samples):
                views.append(adapter.snapshot_views(targets))
        output = adapter.collect_results()
        handovers = [
            (record.node_id, record.previous_station_id, record.target_station_id)
            for record in adapter.handovers()
        ]
    finally:
        if bridge is not None:
            bridge.close()
        adapter.close()
    return views, output, handovers


# -- 1. What each template makes -------------------------------------------------------------------


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_each_template_makes_gateways_and_terminals_that_stand_inside_the_venue(
    template: str,
) -> None:
    stations_wanted, devices_wanted, exponent, station_dbm, terminal_dbm, lifts = EXPECTED[template]
    station_lift, terminal_lift = lifts
    venue = PLACES[template]()
    bundle = assembled(venue, template, description="Made by a template")
    scenario = bundle.scenario
    stations, devices = gateways(bundle), terminals(bundle)

    assert (bundle.bundle_id, bundle.name, bundle.description) == (
        "scene-1",
        "A scene",
        "Made by a template",
    )
    assert bundle.venue == TwinVenueRef(
        venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
    )
    assert (len(stations), len(devices)) == (stations_wanted, devices_wanted)
    assert set(scenario.nodes) == set(stations) | set(devices)
    assert scenario.duration_s == 10.0
    assert all(inside(venue, node.position_m) for node in scenario.nodes.values())
    for node_id in stations:
        assert place_of(bundle, node_id)[2] == station_lift
        assert mobility_of(bundle, node_id) == ModelSpecRef(type="mob.static.v1", version="1.0.0")
        assert scenario.nodes[node_id].metadata["terminal_type"] == "base_station"
    for node_id in devices:
        assert place_of(bundle, node_id)[2] == terminal_lift
        assert scenario.nodes[node_id].metadata["terminal_type"] != "base_station"

    assert scenario.environment.propagation == ModelSpecRef(
        type="prop.log_distance.v1", version="1.0.0", params={"exponent": exponent}
    )
    for node_id, node in scenario.nodes.items():
        profile = scenario.node_profiles[node.profile_id]
        assert len(profile.interfaces) == 1
        radio = profile.interfaces[0]
        assert (radio.band_center_hz, radio.bandwidth_hz) == (2.4e9, 20e6)
        assert radio.antenna == ModelSpecRef(type="ant.isotropic.v1", version="1.0.0", params={})
        assert radio.protocol_stack.type == "mac.tdma.v1"
        assert radio.protocol_stack.version == "1.0.0"
        assert radio.protocol_stack.params == {
            "frame_duration_s": 0.01,
            "slots_per_frame": max(10, len(scenario.nodes)),
        }
        assert radio.tx_power_dbm == (station_dbm if node_id in stations else terminal_dbm)
    assert set(scenario.traffic_flows) == {f"flow-{index}" for index in range(devices_wanted)}
    for flow in scenario.traffic_flows.values():
        assert flow.src_node_id in devices and flow.dst_node_id in stations
        assert flow.model == ModelSpecRef(
            type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 20.0}
        )
        assert (flow.start_s, flow.stop_s, flow.packet_size_bytes, flow.mcs) == (0.0, 10.0, 64, 0)


# -- 1b. Where each template puts its nodes --------------------------------------------------------


def test_a_campus_puts_its_gateways_on_a_grid_across_the_venue() -> None:
    bundle = assembled(park(), "campus_grid")
    devices = terminals(bundle)

    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (120.0, 90.0, 15.0),
        (120.0, 210.0, 15.0),
        (280.0, 90.0, 15.0),
        (280.0, 210.0, 15.0),
    ]
    # With no route to walk, the terminals stand still, each scattered over ground of its own.
    scattered = places_of(bundle, devices)
    assert len(set(scattered)) == 6
    assert all(40.0 <= x <= 360.0 and 30.0 <= y <= 270.0 for x, y, _ in scattered)
    assert all(mobility_of(bundle, node_id).type == "mob.static.v1" for node_id in devices)
    assert {bundle.scenario.nodes[node_id].metadata["terminal_type"] for node_id in devices} == {
        "fixed"
    }


def test_the_scatter_is_drawn_from_the_stream_of_the_venues_own_seed() -> None:
    venue = park()
    bundle = assembled(venue, "campus_grid")
    stream = SeededRng(venue.seed, "scene_assembler")

    # Six terminals over three rows and two columns: the first stands in the first cell, a quarter
    # of the way into it at the least and three quarters at the most.
    x = 40.0 + 160.0 * stream.uniform(0.25, 0.75)
    y = 30.0 + 80.0 * stream.uniform(0.25, 0.75)

    assert place_of(bundle, "term_0") == pytest.approx((x, y, 1.5))


def test_an_office_puts_its_gateways_at_ceiling_level_and_its_terminals_above_the_floor() -> None:
    bundle = assembled(office(), "indoor_office")

    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (18.0, 12.0, 3.0),
        (30.0, 28.0, 3.0),
        (42.0, 12.0, 3.0),
    ]
    assert {z for _, _, z in places_of(bundle, terminals(bundle))} == {1.2}
    assert all(
        6.0 <= x <= 54.0 and 4.0 <= y <= 36.0 for x, y, _ in places_of(bundle, terminals(bundle))
    )


def test_a_corridor_spaces_its_gateways_along_its_longest_route_and_walks_terminals_on_it() -> None:
    short = road("lane", (30.0, 50.0, 0.0), (80.0, 50.0, 0.0))
    bundle = assembled(corridor(routes=(short, *corridor().routes)), "corridor_handover")
    scenario = bundle.scenario

    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (165.0, 30.0, 15.0),
        (300.0, 30.0, 15.0),
        (435.0, 30.0, 15.0),
    ]
    # The corners of a walk are offsets from the node's own position, which is where it sets out:
    # one terminal from each end of the road, each towards the other.
    assert place_of(bundle, "term_0") == (30.0, 30.0, 1.5)
    assert mobility_of(bundle, "term_0").params == {
        "waypoints_m": [[0.0, 0.0, 0.0], [540.0, 0.0, 0.0]],
        "speed_mps": 40.0,
        "closed_loop": False,
    }
    assert place_of(bundle, "term_1") == (570.0, 30.0, 1.5)
    assert mobility_of(bundle, "term_1").params == {
        "waypoints_m": [[0.0, 0.0, 0.0], [-540.0, 0.0, 0.0]],
        "speed_mps": 40.0,
        "closed_loop": False,
    }
    assert scenario.nodes["term_0"].metadata == {
        "terminal_type": "vehicle",
        "route_id": "road",
        "speed_mps": "40.0",
    }
    # Each terminal sends to the gateway it stands nearest at the start.
    assert (scenario.traffic_flows["flow-0"].dst_node_id) == "gw_0"
    assert (scenario.traffic_flows["flow-1"].dst_node_id) == "gw_2"


def test_a_corridor_whose_venue_has_no_route_lies_along_the_longer_axis_of_the_venue() -> None:
    bundle = assembled(corridor(routes=()), "corridor_handover")

    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (180.0, 30.0, 15.0),
        (300.0, 30.0, 15.0),
        (420.0, 30.0, 15.0),
    ]
    assert rounded(sorted(places_of(bundle, terminals(bundle)))) == [
        (60.0, 30.0, 1.5),
        (540.0, 30.0, 1.5),
    ]
    assert [mobility_of(bundle, node_id).params for node_id in terminals(bundle)] == [
        {
            "waypoints_m": [[0.0, 0.0, 0.0], [480.0, 0.0, 0.0]],
            "speed_mps": 1.0,
            "closed_loop": False,
        },
        {
            "waypoints_m": [[0.0, 0.0, 0.0], [-480.0, 0.0, 0.0]],
            "speed_mps": 1.0,
            "closed_loop": False,
        },
    ]


def test_terminals_are_dealt_along_the_venues_routes_and_walk_them_both_ways() -> None:
    aisle = road("aisle", (6.0, 20.0, 0.0), (54.0, 20.0, 0.0), speed_mps=1.2)
    bundle = assembled(office(routes=(aisle,)), "indoor_office")
    devices = terminals(bundle)

    # Four terminals share the aisle: one sets out from each end, and one from each third of the
    # way; the second and the fourth walk it backwards.
    assert rounded(places_of(bundle, devices)) == [
        (6.0, 20.0, 1.2),
        (22.0, 20.0, 1.2),
        (38.0, 20.0, 1.2),
        (54.0, 20.0, 1.2),
    ]
    assert [corners_of(bundle, node_id) for node_id in devices] == [
        [(0.0, 0.0, 0.0), (48.0, 0.0, 0.0)],
        [(0.0, 0.0, 0.0), (-16.0, 0.0, 0.0)],
        [(0.0, 0.0, 0.0), (16.0, 0.0, 0.0)],
        [(0.0, 0.0, 0.0), (-48.0, 0.0, 0.0)],
    ]
    for node_id in devices:
        mobility = mobility_of(bundle, node_id)
        assert (mobility.type, mobility.params["speed_mps"], mobility.params["closed_loop"]) == (
            "mob.waypoints.v1",
            1.2,
            False,
        )
    assert {bundle.scenario.nodes[node_id].metadata["route_id"] for node_id in devices} == {"aisle"}
    assert {bundle.scenario.nodes[node_id].metadata["terminal_type"] for node_id in devices} == {
        "pedestrian"
    }


def test_a_closed_route_is_walked_round_and_round() -> None:
    loop = road(
        "loop",
        (140.0, 110.0, 1.5),
        (260.0, 110.0, 1.5),
        (260.0, 190.0, 1.5),
        (140.0, 190.0, 1.5),
        speed_mps=1.4,
        closed=True,
    )
    bundle = assembled(park(routes=(loop,)), "campus_grid", num_terminals=1)

    assert place_of(bundle, "term_0") == (140.0, 110.0, 1.5)
    # A route lies on the ground; the terminal walks it at its own height, so no corner rises. The
    # corner the terminal stands on is not listed: the loop closes from the last corner to it.
    assert corners_of(bundle, "term_0") == [
        (0.0, 0.0, 0.0),
        (120.0, 0.0, 0.0),
        (120.0, 80.0, 0.0),
        (0.0, 80.0, 0.0),
    ]
    mobility = mobility_of(bundle, "term_0")
    assert (mobility.type, mobility.params["speed_mps"], mobility.params["closed_loop"]) == (
        "mob.waypoints.v1",
        1.4,
        True,
    )


# -- 2. What the caller chooses --------------------------------------------------------------------


def test_the_band_the_power_the_rate_and_the_length_are_the_callers_to_choose() -> None:
    bundle = assembled(
        park(),
        "campus_grid",
        band_center_hz=3.5e9,
        bandwidth_hz=10e6,
        tx_power_dbm=12.5,
        rate_pps=5.0,
        duration_s=2.5,
    )
    scenario = bundle.scenario

    assert scenario.duration_s == 2.5
    for profile in scenario.node_profiles.values():
        [radio] = profile.interfaces
        assert (radio.band_center_hz, radio.bandwidth_hz, radio.tx_power_dbm) == (3.5e9, 10e6, 12.5)
    for flow in scenario.traffic_flows.values():
        assert flow.model.params == {"rate_pps": 5.0}
        assert (flow.start_s, flow.stop_s) == (0.0, 2.5)


def test_the_counts_are_the_callers_to_choose_and_every_node_gets_a_slot_of_its_own() -> None:
    bundle = assembled(park(), "campus_grid", num_gateways=12, num_terminals=10)
    scenario = bundle.scenario

    assert (len(gateways(bundle)), len(terminals(bundle))) == (12, 10)
    assert len(scenario.nodes) == 22
    for profile in scenario.node_profiles.values():
        assert profile.interfaces[0].protocol_stack.params["slots_per_frame"] == 22

    # Every interface takes its rank modulo the frame: with a slot for every node, no two of them
    # are given the same slot however many there are, up to the limits.
    biggest = assembled(
        park(), "campus_grid", num_gateways=MAX_GATEWAYS, num_terminals=MAX_TERMINALS
    )
    assert len(biggest.scenario.nodes) == MAX_GATEWAYS + MAX_TERMINALS
    for profile in biggest.scenario.node_profiles.values():
        assert profile.interfaces[0].protocol_stack.params["slots_per_frame"] == (
            MAX_GATEWAYS + MAX_TERMINALS
        )
    assert compiled(biggest).build_plan_digest


def test_the_same_venue_and_arguments_give_the_same_scene_and_another_seed_scatters() -> None:
    venue = park()
    first = assembled(venue, "campus_grid")

    assert sha256_canonical(assembled(venue, "campus_grid")) == sha256_canonical(first)
    assert assembled(venue, "campus_grid") == first

    other = assembled(venue, "campus_grid", seed=99)
    assert sha256_canonical(other) != sha256_canonical(first)
    assert places_of(other, terminals(first)) != places_of(first, terminals(first))
    assert places_of(other, gateways(first)) == places_of(first, gateways(first))
    # The seed given stands in for the venue's own, and the run is seeded with it too.
    assert (first.scenario.base_seed, other.scenario.base_seed) == (venue.seed, 99)
    assert places_of(assembled(park(seed=99), "campus_grid"), terminals(first)) == places_of(
        other, terminals(first)
    )

    # Where nothing is scattered, the seed moves nothing.
    line = corridor()
    walks = terminals(assembled(line, "corridor_handover"))
    assert places_of(assembled(line, "corridor_handover", seed=99), walks) == places_of(
        assembled(line, "corridor_handover"), walks
    )


# -- 3. Compiled and run on the reference engine ---------------------------------------------------


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
@pytest.mark.parametrize("policy", [False, True], ids=["engine-alone", "with-the-policy"])
def test_every_template_compiles_and_its_packets_reach_their_gateway(
    template: str, policy: bool
) -> None:
    bundle = assembled(PLACES[template](), template)

    _, output, _ = driven(bundle, policy=policy)

    metrics = output.metrics_summary
    assert metrics.total_e2e_packets_sent == 20.0 * 10.0 * len(terminals(bundle))
    assert metrics.total_e2e_packets_delivered > 0.7 * metrics.total_e2e_packets_sent


def test_a_corridor_terminal_walks_its_route_from_where_it_stands_and_stays_inside_the_venue() -> (
    None
):
    venue = corridor()
    bundle = assembled(venue, "corridor_handover")
    samples_at = (0.0, 2.5, 5.0, 7.5, 10.0)

    views, _, _ = driven(bundle, policy=True, samples=samples_at)

    for at_s, view in zip(samples_at, views, strict=True):
        # Forty metres a second along the road, from where the terminal stands.
        assert view["node:term_0"].extra["position_m"] == pytest.approx(
            [30.0 + 40.0 * at_s, 30.0, 1.5]
        )
        assert view["node:term_1"].extra["position_m"] == pytest.approx(
            [570.0 - 40.0 * at_s, 30.0, 1.5]
        )
        for node_id in bundle.scenario.nodes:
            where = tuple(view[f"node:{node_id}"].extra["position_m"])
            assert inside(venue, where), (node_id, at_s, where)


def test_a_corridor_terminal_is_handed_over_gateway_by_gateway_and_still_reaches_its_own() -> None:
    """Each terminal sends to the gateway nearest to where it starts. As it walks the corridor it
    is handed to the next gateway and the next, and from then on its packets reach their own
    gateway over the backhaul between peers."""
    bundle = assembled(corridor(), "corridor_handover")

    _, output, handovers = driven(bundle, policy=True)

    assert ("term_0", "gw_0", "gw_1") in handovers
    assert ("term_0", "gw_1", "gw_2") in handovers
    assert ("term_1", "gw_2", "gw_1") in handovers
    assert ("term_1", "gw_1", "gw_0") in handovers
    assert {terminal for terminal, _, _ in handovers} == {"term_0", "term_1"}

    records = output.packet_records
    # The first hop of a packet of terminal 0 that was sent to a gateway other than its own.
    through_a_peer = [
        record
        for record in records
        if record.lineage.flow_id == "flow-0"
        and record.lineage.hop_id == 0
        and record.dst_node_id != "gw_0"
        and record.delivered_hop
    ]
    assert {record.dst_node_id for record in through_a_peer} == {"gw_1", "gw_2"}
    # ...and packets sent after the first handover still arrive at their own gateway, end to end.
    arrived = [
        record
        for record in records
        if record.lineage.flow_id == "flow-0" and record.delivered_e2e and record.sim_time_s > 6.5
    ]
    assert len(arrived) > 60


def test_an_assembled_scene_runs_through_the_runner_and_its_trace_is_archived(
    tmp_path: Path,
) -> None:
    """The way the gateway runs a scene: the runner steps the engine and the policy together and
    writes the run's traces into the authoritative store."""
    bundle = assembled(corridor(), "corridor_handover")
    plan = compiled(bundle)

    with SqliteArtifactStore(tmp_path / "store") as store:
        store.save_build_plan(plan)
        bridge = TickBatchedControlBridge(
            plan, {POLICY_KEY: POLICY}, plugins={POLICY_KEY: HandoverA3Policy()}
        )
        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
        checksum = manifest.artifact_checksums["packet_trace"]
        archived = store.verify_file_sha256(trace_uri("packet_trace", checksum), checksum)
        records = read_packet_trace_parquet(archived)

    assert manifest.termination_reason == "completed"
    assert {record.lineage.flow_id for record in records if record.delivered_e2e} == {
        "flow-0",
        "flow-1",
    }
    # The corridor's own walk: each terminal was handed on to the next gateway and the next.
    assert any(
        record.lineage.flow_id == "flow-0"
        and record.lineage.hop_id == 0
        and record.dst_node_id == "gw_2"
        and record.delivered_hop
        for record in records
    )


# -- 4. Gateways as peers --------------------------------------------------------------------------


def backhaul_of(bundle: TwinSceneBundle) -> set[tuple[str, str]]:
    return {
        (link.src_node_id, link.dst_node_id)
        for link in bundle.scenario.logical_links.values()
        if link.link_role is LinkRole.RELAY
    }


def access_of(bundle: TwinSceneBundle) -> set[tuple[str, str]]:
    return {
        (link.src_node_id, link.dst_node_id)
        for link in bundle.scenario.logical_links.values()
        if link.link_role is LinkRole.ACCESS
    }


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
@pytest.mark.parametrize("count", [1, 2, 3, 4, 5, 7, 12, MAX_GATEWAYS])
def test_gateways_are_peers_joined_by_a_connected_backhaul_and_never_by_a_relay_node(
    template: str, count: int
) -> None:
    bundle = assembled(PLACES[template](), template, num_gateways=count, num_terminals=2)
    stations, devices = gateways(bundle), terminals(bundle)

    assert len(stations) == count
    assert NodeRole.RELAY not in {role_of(bundle, node_id) for node_id in bundle.scenario.nodes}
    assert {role_of(bundle, node_id) for node_id in stations} == {NodeRole.GATEWAY}
    assert len(set(places_of(bundle, stations))) == count

    backhaul = backhaul_of(bundle)
    # Every backhaul link runs both ways, between two gateways, over the radio each one mounts.
    assert backhaul == {(target, source) for source, target in backhaul}
    assert all(source in stations and target in stations for source, target in backhaul)
    assert all(
        (link.src_interface_id, link.dst_interface_id) == ("rf0", "rf0")
        for link in bundle.scenario.logical_links.values()
    )
    # The gateways form one network: every one can be reached from the first over the backhaul.
    reached = {stations[0]}
    while beyond := {target for source, target in backhaul if source in reached} - reached:
        reached |= beyond
    assert reached == set(stations)
    if count == 1:
        assert backhaul == set()
    # A terminal is linked to every gateway, both ways, so that it can be handed to any of them.
    wanted = {(device, station) for device in devices for station in stations}
    assert access_of(bundle) == wanted | {(target, source) for source, target in wanted}


def test_a_corridor_joins_its_gateways_in_a_line_and_a_campus_grid_in_a_ring() -> None:
    assert backhaul_of(assembled(corridor(), "corridor_handover")) == {
        ("gw_0", "gw_1"),
        ("gw_1", "gw_0"),
        ("gw_1", "gw_2"),
        ("gw_2", "gw_1"),
    }
    assert backhaul_of(assembled(park(), "campus_grid")) == {
        ("gw_0", "gw_1"),
        ("gw_1", "gw_0"),
        ("gw_0", "gw_2"),
        ("gw_2", "gw_0"),
        ("gw_1", "gw_3"),
        ("gw_3", "gw_1"),
        ("gw_2", "gw_3"),
        ("gw_3", "gw_2"),
    }


# -- 5. Kept in the store beside its venue ---------------------------------------------------------


@pytest.mark.parametrize("live_site", [False, True], ids=["no-live-site", "a-live-site"])
def test_the_store_keeps_the_scene_beside_its_venue(tmp_path: Path, live_site: bool) -> None:
    locked = ("rru-live-1", "rru-live-2") if live_site else ()
    venue = park(site_boundary=boundary(*locked))
    bundle = assembled(venue, "campus_grid")

    assert bundle.venue.sha256 == sha256_canonical(venue)
    assert set(locked) <= set(bundle.scenario.nodes)
    with SqliteArtifactStore(tmp_path / "store") as store, TwinStore(store) as twin:
        twin.save_venue(venue)
        assert twin.save_scene_bundle(bundle) == sha256_canonical(bundle)
        assert twin.get_scene_bundle("scene-1") == bundle


def test_the_store_still_refuses_a_scene_that_leaves_out_a_locked_node(tmp_path: Path) -> None:
    """The guard the assembler is built to pass is a real one: without the node it refuses."""
    venue = park(site_boundary=boundary("rru-live-1", "rru-live-2"))
    kept = assembled(venue, "campus_grid")
    nodes = {key: node for key, node in kept.scenario.nodes.items() if key != "rru-live-2"}
    without = kept.model_copy(
        update={"scenario": kept.scenario.model_copy(update={"nodes": nodes})}
    )

    with SqliteArtifactStore(tmp_path / "store") as store, TwinStore(store) as twin:
        twin.save_venue(venue)
        with pytest.raises(SemanticValidationError) as refused:
            twin.save_scene_bundle(without)

    assert refused.value.details["reason"] == "locked_node_missing"


# -- 6. The boundary of a Live Site ----------------------------------------------------------------


def test_the_gateways_a_live_site_locks_are_the_first_slots_and_the_venue_is_left_alone() -> None:
    locked = ("rru-live-1", "rru-live-2", "rru-live-3", "rru-live-4")
    venue = corridor(site_boundary=boundary(*locked))
    before = venue.model_dump(mode="json")

    # Three gateways is the corridor's own count; the scene is raised to hold the four locked ones.
    bundle = assembled(venue, "corridor_handover")

    assert gateways(bundle) == sorted(locked)
    assert len(terminals(bundle)) == 2
    assert venue.model_dump(mode="json") == before
    assert venue.site_boundary == boundary(*locked)

    fewer = assembled(corridor(site_boundary=boundary("rru-live-1")), "corridor_handover")
    assert gateways(fewer) == ["gw_0", "gw_1", "rru-live-1"]

    # A locked id that reads like one of the assembler's own never names two nodes.
    alike = assembled(park(site_boundary=boundary("gw_1", "term_0")), "campus_grid")
    assert len(alike.scenario.nodes) == 10
    assert {"gw_0", "gw_1", "gw_2", "term_0", "term_1"} <= set(alike.scenario.nodes)
    assert role_of(alike, "term_0") is NodeRole.GATEWAY


def test_fewer_gateways_than_the_live_site_locks_is_refused() -> None:
    venue = corridor(site_boundary=boundary("rru-live-1", "rru-live-2", "rru-live-3"))

    with pytest.raises(SchemaValidationError) as refused:
        assembled(venue, "corridor_handover", num_gateways=2)

    assert refused.value.details["reason"] == "locked_node_count_exceeded"
    assert refused.value.http_status == 400
    assert len(gateways(assembled(venue, "corridor_handover", num_gateways=3))) == 3


def test_a_live_site_that_locks_more_gateways_than_a_scene_may_hold_is_refused() -> None:
    locked = tuple(f"rru-live-{index}" for index in range(MAX_GATEWAYS + 1))
    venue = corridor(site_boundary=boundary(*locked))

    with pytest.raises(SchemaValidationError) as refused:
        assembled(venue, "corridor_handover")

    assert refused.value.details["reason"] == "too_many_gateways"
    one_fewer = corridor(site_boundary=boundary(*locked[:-1]))
    assert len(gateways(assembled(one_fewer, "corridor_handover"))) == MAX_GATEWAYS


@pytest.mark.parametrize("blank", ["", "   ", "\t"], ids=["empty", "spaces", "a-tab"])
def test_a_live_site_that_locks_a_node_by_a_blank_id_is_refused(blank: str) -> None:
    """The venue's own contract lets a locked id be blank. A node of a scene cannot be named by
    nothing, and the refusal is the assembler's own and not a bare error from the contract."""
    venue = park(site_boundary=boundary("rru-live-1", blank))

    with pytest.raises(SchemaValidationError) as refused:
        assembled(venue, "campus_grid")

    assert refused.value.details["reason"] == "invalid_option"
    assert refused.value.http_status == 400


# -- 7. The handover policy ------------------------------------------------------------------------


def test_the_handover_policy_is_bound_over_every_node_asking_no_destination() -> None:
    scenario = assembled(park(), "campus_grid").scenario

    [binding] = scenario.plugin_bindings.values()
    assert (binding.plugin_id, binding.plugin_version) == ("plugins_examples.handover_a3", "1.0.0")
    assert binding.scope == ControlScope(all_nodes=True)
    assert binding.trigger == TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=200.0)
    assert binding.params == {}

    tuned = assembled(
        park(), "campus_grid", policy_params={"hysteresis_db": 6.0, "time_to_trigger_s": 0.5}
    ).scenario
    [binding] = tuned.plugin_bindings.values()
    assert binding.params == {"hysteresis_db": 6.0, "time_to_trigger_s": 0.5}
    # With several gateways nothing names a destination: every destination is redirected alike.
    assert "destination_node_id" not in binding.params
    named = assembled(park(), "campus_grid", policy_params={"destination_node_id": "gw_0"}).scenario
    [binding] = named.plugin_bindings.values()
    assert binding.params == {"destination_node_id": "gw_0"}


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_scene_can_be_made_without_the_handover_policy(template: str) -> None:
    bundle = assembled(PLACES[template](), template, enable_handover=False)

    assert bundle.scenario.plugin_bindings == {}
    assert compiled(bundle)


@pytest.mark.parametrize(
    "params",
    [
        {"hysteresis": 3.0},
        {"hysteresis_db": "3"},
        {"hysteresis_db": True},
        {"hysteresis_db": None},
        {"time_to_trigger_s": -1.0},
        {"min_time_of_stay_s": -0.5},
        {"min_target_rsrp_dbm": math.nan},
        {"min_target_rsrp_dbm": math.inf},
        {"hysteresis_db": 10**400},
        {"hysteresis_db": -(10**5000)},
        {"destination_node_id": ""},
        {"destination_node_id": 3},
        ["hysteresis_db"],
        "hysteresis_db",
        3,
    ],
    ids=[
        "unknown-key",
        "a-string-for-a-number",
        "a-bool-for-a-number",
        "nothing-for-a-number",
        "a-negative-time-to-trigger",
        "a-negative-time-of-stay",
        "nan",
        "infinite",
        "an-integer-too-large-for-a-float",
        "an-integer-with-too-many-digits-to-write",
        "an-empty-destination",
        "a-number-for-a-destination",
        "a-list",
        "a-string",
        "a-number",
    ],
)
def test_policy_parameters_the_policy_does_not_take_are_refused(params: Any) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        assembled(park(), "campus_grid", policy_params=params)

    assert refused.value.details["reason"] == "invalid_policy_params"
    assert refused.value.http_status == 400


# -- 8. What is refused ----------------------------------------------------------------------------


REFUSED = [
    pytest.param({"template": "campus_ring"}, "unknown_template", id="unknown-template"),
    pytest.param({"template": None}, "unknown_template", id="no-template"),
    pytest.param({"template": 3}, "unknown_template", id="a-number-for-a-template"),
    pytest.param({"num_gateways": 0}, "invalid_count", id="no-gateways"),
    pytest.param({"num_gateways": -3}, "invalid_count", id="negative-gateways"),
    pytest.param({"num_gateways": 2.0}, "invalid_option", id="a-float-for-gateways"),
    pytest.param({"num_gateways": True}, "invalid_option", id="a-bool-for-gateways"),
    pytest.param({"num_gateways": "4"}, "invalid_option", id="a-string-for-gateways"),
    pytest.param({"num_gateways": MAX_GATEWAYS + 1}, "too_many_gateways", id="too-many-gateways"),
    pytest.param({"num_terminals": 0}, "invalid_count", id="no-terminals"),
    pytest.param({"num_terminals": -1}, "invalid_count", id="negative-terminals"),
    pytest.param({"num_terminals": 2.5}, "invalid_option", id="a-float-for-terminals"),
    pytest.param({"num_terminals": False}, "invalid_option", id="a-bool-for-terminals"),
    pytest.param({"num_terminals": MAX_TERMINALS + 1}, "invalid_count", id="too-many-terminals"),
    pytest.param({"duration_s": 0}, "invalid_option", id="no-duration"),
    pytest.param({"duration_s": -1.0}, "invalid_option", id="negative-duration"),
    pytest.param({"duration_s": math.nan}, "invalid_option", id="nan-duration"),
    pytest.param({"duration_s": math.inf}, "invalid_option", id="infinite-duration"),
    pytest.param({"duration_s": True}, "invalid_option", id="a-bool-for-duration"),
    pytest.param({"duration_s": "10"}, "invalid_option", id="a-string-for-duration"),
    pytest.param({"duration_s": 10**400}, "invalid_option", id="a-duration-too-large-to-write"),
    pytest.param({"bandwidth_hz": 10**400}, "invalid_option", id="a-bandwidth-too-large-to-write"),
    pytest.param({"band_center_hz": -1}, "invalid_option", id="negative-band"),
    pytest.param({"band_center_hz": 0}, "invalid_option", id="no-band"),
    pytest.param({"band_center_hz": math.nan}, "invalid_option", id="nan-band"),
    pytest.param({"bandwidth_hz": 0}, "invalid_option", id="no-bandwidth"),
    pytest.param({"bandwidth_hz": -20e6}, "invalid_option", id="negative-bandwidth"),
    pytest.param({"bandwidth_hz": math.inf}, "invalid_option", id="infinite-bandwidth"),
    pytest.param({"rate_pps": 0}, "invalid_option", id="no-rate"),
    pytest.param({"rate_pps": -5.0}, "invalid_option", id="negative-rate"),
    pytest.param({"rate_pps": math.nan}, "invalid_option", id="nan-rate"),
    pytest.param({"tx_power_dbm": math.inf}, "invalid_option", id="infinite-power"),
    pytest.param({"tx_power_dbm": -math.inf}, "invalid_option", id="negative-infinite-power"),
    pytest.param({"tx_power_dbm": True}, "invalid_option", id="a-bool-for-power"),
    pytest.param({"tx_power_dbm": "30"}, "invalid_option", id="a-string-for-power"),
    pytest.param({"bundle_id": ""}, "invalid_option", id="no-bundle-id"),
    pytest.param({"bundle_id": "  "}, "invalid_option", id="a-blank-bundle-id"),
    pytest.param({"bundle_id": None}, "invalid_option", id="nothing-for-a-bundle-id"),
    pytest.param({"bundle_id": 1}, "invalid_option", id="a-number-for-a-bundle-id"),
    pytest.param({"name": ""}, "invalid_option", id="no-name"),
    pytest.param({"name": "\t"}, "invalid_option", id="a-blank-name"),
    pytest.param({"name": b"Scene"}, "invalid_option", id="bytes-for-a-name"),
    pytest.param({"description": None}, "invalid_option", id="nothing-for-a-description"),
    pytest.param({"description": 3}, "invalid_option", id="a-number-for-a-description"),
    pytest.param({"seed": -1}, "invalid_option", id="negative-seed"),
    pytest.param({"seed": True}, "invalid_option", id="a-bool-for-a-seed"),
    pytest.param({"seed": 1.5}, "invalid_option", id="a-float-for-a-seed"),
    pytest.param({"seed": "7"}, "invalid_option", id="a-string-for-a-seed"),
    pytest.param({"enable_handover": "no"}, "invalid_option", id="a-string-for-a-switch"),
    pytest.param({"enable_handover": 1}, "invalid_option", id="a-number-for-a-switch"),
]


@pytest.mark.parametrize(("changes", "reason"), REFUSED)
def test_what_makes_no_scene_is_refused_with_its_reason(
    changes: dict[str, Any], reason: str
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        if "template" in changes:  # the template itself is what is refused here
            assemble_scene(park(), bundle_id="scene-1", name="A scene", **changes)
        else:
            assembled(park(), "campus_grid", **changes)

    assert refused.value.details["reason"] == reason
    assert refused.value.http_status == 400


def test_what_is_large_enough_is_taken() -> None:
    # A seed is any whole number from zero up: it is never written as a floating-point number.
    assert assembled(park(), "campus_grid", seed=0).scenario.base_seed == 0
    assert assembled(park(), "campus_grid", seed=2**64).scenario.base_seed == 2**64
    assert assembled(park(), "campus_grid", seed=10**400).scenario.base_seed == 10**400
    # A transmit power is in decibels referred to a milliwatt, and may be below nothing.
    quiet = assembled(park(), "campus_grid", tx_power_dbm=-12.5)
    assert {
        profile.interfaces[0].tx_power_dbm for profile in quiet.scenario.node_profiles.values()
    } == {-12.5}


def test_a_venue_that_is_no_venue_is_refused() -> None:
    not_a_venue: Any = {"venue_id": "park"}
    with pytest.raises(SchemaValidationError) as refused:
        assemble_scene(not_a_venue, bundle_id="scene-1", name="A scene")

    assert refused.value.details["reason"] == "invalid_option"


# -- 9. Obstacles, routes and awkward venues -------------------------------------------------------


def test_a_node_that_would_stand_inside_an_obstacle_is_moved_beside_it() -> None:
    hall = VenueObstacle(
        obstacle_id="hall", shape="box", position_m=(120.0, 90.0, 10.0), size_m=(40.0, 30.0, 20.0)
    )
    turned = VenueObstacle(
        obstacle_id="annex",
        shape="box",
        position_m=(280.0, 90.0, 10.0),
        size_m=(40.0, 20.0, 20.0),
        rotation_deg=(0.0, 0.0, 90.0),
    )
    pillar = VenueObstacle(
        obstacle_id="pillar",
        shape="cylinder",
        position_m=(120.0, 210.0, 5.0),
        size_m=(6.0, 6.0, 10.0),
    )
    wing = VenueObstacle(
        obstacle_id="wing",
        shape="polygon",
        position_m=(280.0, 210.0, 0.0),
        size_m=(40.0, 40.0, 20.0),
        footprint_m=((260.0, 190.0), (300.0, 190.0), (300.0, 230.0), (260.0, 230.0)),
    )
    venue = park(obstacles=(hall, turned, pillar, wing))
    bundle = assembled(venue, "campus_grid")

    # Each of the four places the grid keeps for gateways is taken by a body, of every shape a
    # venue holds. Each gateway steps out of the body to the east, the first clear place looking
    # out in rings: the turned box lies 10 m either way of its centre, the pillar 3 m.
    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (132.5, 210.0, 15.0),
        (145.0, 90.0, 15.0),
        (292.5, 90.0, 15.0),
        (305.0, 210.0, 15.0),
    ]
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(hall, x, y), node_id
        assert not within_footprint(wing, x, y), node_id
        assert math.hypot(x - 120.0, y - 210.0) > 3.0, node_id
        assert not (270.0 <= x <= 290.0 and 70.0 <= y <= 110.0), node_id
        assert inside(venue, place_of(bundle, node_id))


def test_nodes_are_moved_to_the_free_ground_at_the_venues_edge_when_bodies_take_its_middle() -> (
    None
):
    middle = VenueObstacle(
        obstacle_id="estate",
        shape="box",
        position_m=(200.0, 150.0, 10.0),
        size_m=(320.0, 240.0, 20.0),
    )
    venue = park(obstacles=(middle,))
    bundle = assembled(venue, "campus_grid")

    # Looking out in rings, each gateway reaches the free ground beyond the seventh: two to the
    # east, one to the north-east and one to the north-west.
    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (32.5, 155.625, 15.0),
        (207.5, 275.625, 15.0),
        (367.5, 90.0, 15.0),
        (367.5, 210.0, 15.0),
    ]
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(middle, x, y), node_id
        assert inside(venue, node.position_m), node_id
    # No two of them were moved onto the same place.
    assert len(set(places_of(bundle, gateways(bundle)))) == 4
    assert len(set(places_of(bundle, terminals(bundle)))) == 6


def test_a_venue_whose_every_point_is_covered_keeps_its_nodes_where_the_template_put_them() -> None:
    everywhere = VenueObstacle(
        obstacle_id="slab",
        shape="box",
        position_m=(200.0, 150.0, 10.0),
        size_m=(400.0, 300.0, 20.0),
    )
    venue = park(obstacles=(everywhere,))
    bundle = assembled(venue, "campus_grid")

    assert rounded(sorted(places_of(bundle, gateways(bundle)))) == [
        (120.0, 90.0, 15.0),
        (120.0, 210.0, 15.0),
        (280.0, 90.0, 15.0),
        (280.0, 210.0, 15.0),
    ]
    assert all(inside(venue, place_of(bundle, node_id)) for node_id in bundle.scenario.nodes)
    # Where a body covers the venue beyond its very edges, a terminal on its route is left where
    # the route dealt it, as every other node is left where the layout put it.
    street = road("street", (40.0, 150.0, 0.0), (360.0, 150.0, 0.0))
    beyond = VenueObstacle(
        obstacle_id="beyond",
        shape="box",
        position_m=(200.0, 150.0, 10.0),
        size_m=(420.0, 320.0, 20.0),
    )
    on_route = assembled(park(routes=(street,), obstacles=(beyond,)), "campus_grid")
    assert rounded([place_of(on_route, "term_1")]) == [(104.0, 150.0, 1.5)]
    assert all(inside(venue, place_of(on_route, node_id)) for node_id in on_route.scenario.nodes)


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_no_terminal_is_left_inside_a_body_on_its_route_whatever_the_template(
    template: str,
) -> None:
    aisle = road("aisle", (6.0, 20.0, 0.0), (54.0, 20.0, 0.0))
    desk = VenueObstacle(
        obstacle_id="desk", shape="box", position_m=(22.0, 20.0, 0.5), size_m=(4.0, 4.0, 1.0)
    )
    venue = office(routes=(aisle,), obstacles=(desk,))
    bundle = assembled(venue, template, num_terminals=6)

    # The third of six terminals is dealt at 22.8 m along the aisle, where the desk stands.
    assert len(terminals(bundle)) == 6
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(desk, x, y), (template, node_id)
        assert inside(venue, node.position_m), (template, node_id)


def test_a_terminal_is_set_down_beside_a_body_that_stands_where_its_route_takes_it() -> None:
    street = road("street", (40.0, 150.0, 0.0), (360.0, 150.0, 0.0), speed_mps=5.0)
    kiosk = VenueObstacle(
        obstacle_id="kiosk", shape="box", position_m=(104.0, 150.0, 1.5), size_m=(30.0, 30.0, 3.0)
    )
    venue = park(routes=(street,), obstacles=(kiosk,))
    bundle = assembled(venue, "campus_grid")
    samples_at = (0.0, 5.0, 10.0)

    # Of the six terminals dealt along the street the second sets out a fifth of the way along it,
    # where the kiosk stands. It is set down east of the kiosk instead, and its corners are written
    # from there: it walks on west along the street to its far end.
    assert rounded([place_of(bundle, "term_1")]) == [(129.0, 150.0, 1.5)]
    assert corners_of(bundle, "term_1") == [(0.0, 0.0, 0.0), (-89.0, 0.0, 0.0)]
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(kiosk, x, y), node_id
        assert inside(venue, node.position_m), node_id

    views, _, _ = driven(bundle, policy=True, samples=samples_at)
    for at_s, view in zip(samples_at, views, strict=True):
        assert view["node:term_1"].extra["position_m"] == pytest.approx(
            [129.0 - 5.0 * at_s, 150.0, 1.5]
        )
        for node_id in bundle.scenario.nodes:
            where = tuple(view[f"node:{node_id}"].extra["position_m"])
            assert inside(venue, where), (node_id, at_s, where)


def test_the_terminals_dealt_inside_a_barrier_across_the_corridor_stand_beside_it() -> None:
    barrier = VenueObstacle(
        obstacle_id="barrier",
        shape="box",
        position_m=(300.0, 30.0, 1.0),
        size_m=(200.0, 60.0, 2.0),
    )
    venue = corridor(obstacles=(barrier,))
    bundle = assembled(venue, "corridor_handover", num_terminals=6)

    # Six terminals are dealt along the road, 108 m apart. The third and the fourth are dealt
    # where the barrier stands right across the venue: they are set down beyond its two sides, and
    # each walks on from there to the end of the road it was walking towards.
    assert rounded([place_of(bundle, "term_2"), place_of(bundle, "term_3")]) == [
        (189.75, 35.625, 1.5),
        (410.25, 30.0, 1.5),
    ]
    assert corners_of(bundle, "term_2") == [(0.0, 0.0, 0.0), (380.25, -5.625, 0.0)]
    assert corners_of(bundle, "term_3") == [(0.0, 0.0, 0.0), (-380.25, 0.0, 0.0)]
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(barrier, x, y), node_id
        assert inside(venue, node.position_m), node_id

    # Each walks on to the far end of the road it was walking towards, and never leaves the venue.
    views, _, _ = driven(bundle, policy=True, samples=(2.5, 10.0))
    for view in views:
        for node_id in bundle.scenario.nodes:
            where = tuple(view[f"node:{node_id}"].extra["position_m"])
            assert inside(venue, where), (node_id, where)
    assert views[-1]["node:term_2"].extra["position_m"] == pytest.approx([570.0, 30.0, 1.5])
    assert views[-1]["node:term_3"].extra["position_m"] == pytest.approx([30.0, 30.0, 1.5])


def test_a_terminal_dealt_inside_a_polygon_across_the_road_stands_beside_it() -> None:
    crossing = VenueObstacle(
        obstacle_id="crossing",
        shape="polygon",
        position_m=(280.0, 30.0, 0.0),
        size_m=(80.0, 60.0, 2.0),
        footprint_m=((280.0, 0.0), (320.0, 30.0), (280.0, 60.0), (240.0, 30.0)),
    )
    venue = corridor(obstacles=(crossing,))
    bundle = assembled(venue, "corridor_handover", num_terminals=6)

    # The third terminal is dealt at 246 m along the road, inside the diamond where it is widest.
    assert rounded([place_of(bundle, "term_2")]) == [(227.25, 31.875, 1.5)]
    assert corners_of(bundle, "term_2") == [(0.0, 0.0, 0.0), (342.75, -1.875, 0.0)]
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert not within_footprint(crossing, x, y), node_id
        assert inside(venue, node.position_m), node_id


def test_a_terminal_set_down_beside_a_body_on_a_closed_route_still_goes_round() -> None:
    loop = road(
        "loop",
        (140.0, 110.0, 1.5),
        (260.0, 110.0, 1.5),
        (260.0, 190.0, 1.5),
        (140.0, 190.0, 1.5),
        speed_mps=40.0,
        closed=True,
    )
    shed = VenueObstacle(
        obstacle_id="shed", shape="box", position_m=(140.0, 110.0, 1.0), size_m=(10.0, 10.0, 2.0)
    )
    venue = park(routes=(loop,), obstacles=(shed,))
    bundle = assembled(venue, "campus_grid", num_terminals=1)

    # The terminal is set down east of the shed. The corner the shed stands on is left out of its
    # walk, which closes from the last corner back to where the terminal stands: no corner twice,
    # and nothing beyond the venue.
    assert rounded([place_of(bundle, "term_0")]) == [(152.5, 110.0, 1.5)]
    assert corners_of(bundle, "term_0") == [
        (0.0, 0.0, 0.0),
        (107.5, 0.0, 0.0),
        (107.5, 80.0, 0.0),
        (-12.5, 80.0, 0.0),
    ]

    # Run on the engine, it goes round the three corners and comes back to where it was set down,
    # never leaving the venue: one round is 107.5 m, 80 m, 120 m and the 80.97 m back, 9.71 s.
    samples_at = tuple(0.25 * count for count in range(1, 40))
    views, _, _ = driven(bundle, policy=False, samples=samples_at)
    for at_s, view in zip(samples_at, views, strict=True):
        where = tuple(view["node:term_0"].extra["position_m"])
        assert inside(venue, where), (at_s, where)
    gone_round = (107.5 + 80.0 + 120.0 + math.hypot(12.5, 80.0)) / 40.0
    assert samples_at[-1] > gone_round
    assert views[-1]["node:term_0"].extra["position_m"] == pytest.approx(
        [152.5 + 40.0 * (samples_at[-1] - gone_round), 110.0, 1.5]
    )


def test_a_route_too_wide_to_be_written_as_a_walk_is_refused_with_what_was_wrong_named() -> None:
    """The one way a scene can still fail a contract after every option was checked. It is the
    assembler that refuses it, naming the field, and not a bare error from the contract."""
    edge = 1.7976931348623157e308  # the greatest finite number
    across = road("across", (-edge, 0.0, 0.0), (edge, 0.0, 0.0))
    venue = park(bounds_m=(-edge, edge, -1.0, 1.0, 0.0, 10.0), routes=(across,))

    with pytest.raises(SchemaValidationError) as refused:
        assembled(venue, "campus_grid")

    assert refused.value.details["reason"] == "invalid_scene"
    assert refused.value.http_status == 400
    assert "waypoints_m" in refused.value.message


AWKWARD_BOUNDS = [
    pytest.param((0.0, 1e-6, 0.0, 1e-6, 0.0, 1e-6), id="too-small-to-stand-in"),
    pytest.param((0.0, 400.0, 0.0, 300.0, 0.0, 0.5), id="half-a-metre-high"),
    pytest.param((-250.0, 250.0, -120.0, 120.0, 5.0, 35.0), id="about-the-origin"),
    pytest.param((100.0, 100.0 + 1e-9, 7.0, 7.0 + 1e-9, 2.0, 2.0 + 1e-9), id="a-few-ulps-wide"),
    pytest.param(
        (-1e308, 1e308, -1e308, 1e308, 0.0, 1e308), id="too-wide-for-its-width-to-be-written"
    ),
]


@pytest.mark.parametrize("bounds", AWKWARD_BOUNDS)
@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_venue_of_awkward_bounds_still_gets_a_scene_whose_nodes_stand_inside_it(
    template: str, bounds: tuple[float, float, float, float, float, float]
) -> None:
    # The corridor keeps its road, which lies at least partly outside every one of these bounds
    # but the last.
    venue = corridor(bounds_m=bounds)
    bundle = assembled(venue, template)

    for node_id, node in bundle.scenario.nodes.items():
        assert all(math.isfinite(value) for value in node.position_m), node_id
        assert inside(venue, node.position_m), node_id
    compiled(bundle)


def test_a_terminal_walking_a_route_that_leaves_the_venue_stays_inside_it() -> None:
    beyond = road("beyond", (-50.0, 150.0, 0.0), (450.0, 150.0, 0.0), speed_mps=60.0)
    venue = park(routes=(beyond,))
    bundle = assembled(venue, "campus_grid")
    samples_at = (0.0, 2.5, 5.0, 7.5, 10.0)

    # The road is cut where it crosses the venue's edge: of its 500 m, 400 lie inside.
    assert place_of(bundle, "term_0") == (0.0, 150.0, 1.5)
    assert mobility_of(bundle, "term_0").params["waypoints_m"] == [
        [0.0, 0.0, 0.0],
        [400.0, 0.0, 0.0],
    ]
    views, _, _ = driven(bundle, policy=True, samples=samples_at)

    for at_s, view in zip(samples_at, views, strict=True):
        for node_id in terminals(bundle):
            where = tuple(view[f"node:{node_id}"].extra["position_m"])
            assert inside(venue, where), (node_id, at_s, where)


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_venue_with_no_route_at_all_gets_a_scene_that_runs_on_the_engine(template: str) -> None:
    places: Mapping[str, TwinVenue] = {
        "campus_grid": park(),
        "indoor_office": office(),
        "corridor_handover": corridor(routes=()),
    }
    venue = places[template]
    assert venue.routes == ()

    _, output, _ = driven(assembled(venue, template), policy=True)

    assert output.metrics_summary.total_e2e_packets_delivered > 0


# -- 10. A venue that was imported -----------------------------------------------------------------


IMPORTED = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [119.9996, 29.9996],
                            [120.0004, 29.9996],
                            [120.0004, 30.0004],
                            [119.9996, 30.0004],
                            [119.9996, 29.9996],
                        ]
                    ],
                },
                "properties": {"name": "Hall", "height": 24},
            },
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [120.0007, 30.0005],
                            [120.0012, 30.0005],
                            [120.0012, 30.001],
                            [120.0007, 30.001],
                            [120.0007, 30.0005],
                        ]
                    ],
                },
                "properties": {"name": "Workshop", "building:levels": 2},
            },
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[119.9985, 29.9995], [120.0, 29.9996], [120.0015, 29.9995]],
                },
                "properties": {"name": "Main street", "highway": "residential"},
            },
        ],
    }
)


def imported() -> TwinVenue:
    return import_geojson_venue(IMPORTED, venue_id="imported", name="Imported")


def distance_to_leg(start: Position, end: Position, point: Position) -> float:
    """How far ``point`` lies from the straight line between ``start`` and ``end``, on the
    ground."""
    (ax, ay), (bx, by), (px, py) = start[:2], end[:2], point[:2]
    dx, dy = bx - ax, by - ay
    squared = dx * dx + dy * dy
    share = 0.0 if squared == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / squared))
    return math.hypot(px - (ax + share * dx), py - (ay + share * dy))


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_venue_imported_from_geojson_gets_a_scene_beside_its_buildings_and_on_its_street(
    template: str,
) -> None:
    venue = imported()
    assert (len(venue.obstacles), len(venue.routes)) == (2, 1)
    [street] = venue.routes
    legs = list(zip(street.waypoints_m, street.waypoints_m[1:], strict=False))
    bundle = assembled(venue, template)

    assert bundle.venue.sha256 == sha256_canonical(venue)
    for node_id, node in bundle.scenario.nodes.items():
        x, y, _ = node.position_m
        assert inside(venue, node.position_m), node_id
        for obstacle in venue.obstacles:
            assert not within_footprint(obstacle, x, y), (node_id, obstacle.obstacle_id)
    # Every terminal walks the street the document brought, and sets out on it.
    for node_id in terminals(bundle):
        where = place_of(bundle, node_id)
        assert min(distance_to_leg(start, end, where) for start, end in legs) == pytest.approx(0.0)
        assert mobility_of(bundle, node_id).type == "mob.waypoints.v1"
        assert bundle.scenario.nodes[node_id].metadata["route_id"] == street.route_id
    compiled(bundle)


def test_a_scene_of_an_imported_venue_carries_packets_and_is_kept_beside_it(tmp_path: Path) -> None:
    venue = imported()
    bundle = assembled(venue, "campus_grid")

    _, output, _ = driven(bundle, policy=True)
    assert output.metrics_summary.total_e2e_packets_delivered > 0
    with SqliteArtifactStore(tmp_path / "store") as store, TwinStore(store) as twin:
        twin.save_venue(venue)
        assert twin.save_scene_bundle(bundle) == sha256_canonical(bundle)


def test_the_module_exports_what_a_caller_needs() -> None:
    assert assembler.__all__ == [
        "MAX_GATEWAYS",
        "MAX_TERMINALS",
        "SUPPORTED_TEMPLATES",
        "TemplateName",
        "assemble_scene",
    ]
    assert (MAX_GATEWAYS, MAX_TERMINALS, SUPPORTED_TEMPLATES) == (
        32,
        64,
        ("campus_grid", "indoor_office", "corridor_handover"),
    )
