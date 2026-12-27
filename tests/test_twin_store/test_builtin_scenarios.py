"""Seam S1 — the scenes the platform ships, compiled for the Python engine as it is today.

Every built-in scene is compiled with ``compile_scenario`` against the reference engine's
capability manifest, with the platform's own plugin registry and no materializer injected:
nothing the platform ships may need a primitive or a plugin that does not exist yet. The
structure of each network is written out here from the design — what it holds, what moves, which
station serves a terminal, and that no ``Logical Link`` joins a Radio Interface to itself.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pytest

from presets_examples.high_speed_heterogeneous import (
    BASE_STATION_COUNT,
    JAMMER_COUNT,
    MONITOR_COUNT,
    NODE_COUNT,
    RELAY_COUNT,
    TERMINAL_COUNT,
    UAV_COUNT,
    VEHICLE_COUNT,
    build_high_speed_scenario,
    station_id,
    station_x,
)
from presets_examples.venues import (
    build_all_builtin_bundles,
    build_all_builtin_venues,
    build_campus_binjiang_bundles,
    build_campus_binjiang_scenario,
    build_campus_small_scenario,
    build_lab_scenario,
)
from presets_examples.venues.campus_binjiang import (
    LOAD_FACTOR,
    reference_document,
    station_profile_id,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    LinkRole,
    ModelSpecRef,
    NodeRole,
    ScenarioSpec,
    TrafficFlowSpec,
    TriggerKind,
    TwinSceneBundle,
    TwinVenue,
    sha256_canonical,
)
from wsim.contracts.enums import LoadLevel
from wsim.engine_ref import reference_capability_manifest
from wsim.engine_ref.primitives import build_mobility
from wsim.scheduler.official import official_plugins

#: The ``Engine Primitive``s the Python engine provides in the wave these scenes are written.
PRIMITIVES_OF_THE_PYTHON_ENGINE = frozenset(
    {
        "mob.static.v1",
        "mob.linear.v1",
        "mob.waypoints.v1",
        "mac.tdma.v1",
        "mac.csma.v1",
        "mac.tx_only.v1",
        "mac.ul_grant.v1",
        "prop.log_distance.v1",
        "prop.free_space.v1",
        "ant.isotropic.v1",
        "ant.directional.v1",
        "traffic.cbr.v1",
        "traffic.poisson.v1",
        "jammer.barrage.v1",
        "jammer.pulsed.v1",
        "fault.node_outage.v1",
        "fault.link_outage.v1",
    }
)

BUNDLE_IDS = (
    "campus-binjiang-uplink-grant",
    "campus-binjiang-handover-at-the-edge",
    "campus-binjiang-handover-over-capacity",
    "campus-small-walk",
    "campus-walk",
    "lab-studio-patrol-marked-walks",
    "factory-demo-agv-inspection",
    "factory-demo-field-reconstruction",
    "factory-demo-video-backhaul",
    "factory-demo-robot-coordination",
    "factory-demo-bs-coordination",
    "high-speed-hetero",
)

FACTORY_DEMONSTRATIONS = BUNDLE_IDS[6:11]


@pytest.fixture(scope="module")
def bundles() -> Mapping[str, TwinSceneBundle]:
    return {bundle.bundle_id: bundle for bundle in build_all_builtin_bundles()}


@pytest.fixture(scope="module")
def venues() -> Mapping[str, TwinVenue]:
    return {venue.venue_id: venue for venue in build_all_builtin_venues()}


def roles(spec: ScenarioSpec) -> dict[NodeRole, list[str]]:
    """The node ids of a scenario, grouped by the role of their ``Node Profile``."""
    grouped: dict[NodeRole, list[str]] = {}
    for node_id, node in spec.nodes.items():
        grouped.setdefault(spec.node_profiles[node.profile_id].role, []).append(node_id)
    return grouped


def types(spec: ScenarioSpec) -> Counter[str]:
    return Counter(node.metadata["terminal_type"] for node in spec.nodes.values())


def model_slots(spec: ScenarioSpec) -> list[ModelSpecRef]:
    """Every reference to a model the scenario holds."""
    slots = [spec.environment.propagation]
    for item in spec.node_profiles.values():
        slots.append(item.mobility)
        for interface in item.interfaces:
            slots += [interface.antenna, interface.protocol_stack]
    slots += [flow.model for flow in spec.traffic_flows.values()]
    slots += [jammer.waveform for jammer in spec.jammers.values()]
    slots += [fault.rule for fault in spec.faults.values()]
    return slots


def mounted(spec: ScenarioSpec) -> set[tuple[str, str]]:
    """Every Radio Interface the scenario mounts, as ``(node_id, interface_id)``."""
    return {
        (node_id, interface.interface_id)
        for node_id, node in spec.nodes.items()
        for interface in spec.node_profiles[node.profile_id].interfaces
    }


def inside(venue: TwinVenue, position: tuple[float, ...]) -> bool:
    min_x, max_x, min_y, max_y, min_z, max_z = venue.bounds_m
    x, y, z = position
    return min_x <= x <= max_x and min_y <= y <= max_y and min_z <= z <= max_z


def moves_to(spec: ScenarioSpec, node_id: str, seconds: float) -> tuple[float, float, float]:
    """Where a node that moves in a straight line stands after ``seconds``."""
    node = spec.nodes[node_id]
    x, y, z = node.position_m
    vx, vy, vz = spec.node_profiles[node.profile_id].mobility.params["velocity_mps"]
    return x + vx * seconds, y + vy * seconds, z + vz * seconds


def uplinks(spec: ScenarioSpec, terminal_id: str, stations: set[str]) -> list[str]:
    return [
        link.link_id
        for link in spec.logical_links.values()
        if link.src_node_id == terminal_id and link.dst_node_id in stations
    ]


# -- every scene -----------------------------------------------------------


def test_twelve_scenes_are_shipped_for_the_six_venues(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    """The park ships at each of its three ``Load Level`` s, within capacity first; every other
    venue ships one scene, or the demonstrations it is made of."""
    assert list(bundles) == list(BUNDLE_IDS)
    assert [bundle.venue.venue_id for bundle in bundles.values()] == [
        *["campus-binjiang"] * 3,
        "campus-small",
        "campus-walk",
        "lab-studio",
        *["factory-demo"] * 5,
        "high-speed-hetero",
    ]


@pytest.mark.parametrize("bundle_id", BUNDLE_IDS)
def test_every_builtin_scene_compiles_for_the_python_engine(
    bundles: Mapping[str, TwinSceneBundle], bundle_id: str
) -> None:
    scene = bundles[bundle_id]

    plan = compile_scenario(
        scene.scenario, reference_capability_manifest(), plugins=official_plugins().manifests
    )

    assert plan.expanded_scenario == scene.scenario
    assert plan.scenario_canonical_digest == sha256_canonical(scene.scenario)


def test_no_builtin_scene_has_a_link_that_loops_or_names_an_interface_it_does_not_mount(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    for scene in bundles.values():
        spec = scene.scenario
        mounted_interfaces = mounted(spec)

        assert not [
            link.link_id
            for link in spec.logical_links.values()
            if (link.src_node_id, link.src_interface_id)
            == (link.dst_node_id, link.dst_interface_id)
        ], scene.bundle_id
        assert not [
            link.link_id
            for link in spec.logical_links.values()
            if (link.src_node_id, link.src_interface_id) not in mounted_interfaces
            or (link.dst_node_id, link.dst_interface_id) not in mounted_interfaces
        ], scene.bundle_id


def test_every_builtin_scene_names_only_primitives_the_python_engine_provides(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    for scene in bundles.values():
        slots = model_slots(scene.scenario)

        provided = {item.primitive_id for item in reference_capability_manifest().primitives}
        assert {slot.type for slot in slots} <= PRIMITIVES_OF_THE_PYTHON_ENGINE, scene.bundle_id
        assert {slot.type for slot in slots} <= provided, scene.bundle_id
        assert {slot.version for slot in slots} == {"1.0.0"}


def test_every_builtin_scene_runs_sixty_seconds_and_names_its_venue_as_it_is_built(
    bundles: Mapping[str, TwinSceneBundle], venues: Mapping[str, TwinVenue]
) -> None:
    for scene in bundles.values():
        venue = venues[scene.venue.venue_id]

        assert scene.scenario.duration_s == 60.0, scene.bundle_id
        assert scene.venue == venue_ref_of(venue)
        assert scene.timeline_actions, scene.bundle_id
        assert max(action.at_s for action in scene.timeline_actions) < 60.0
        for action in scene.timeline_actions:
            assert action.target_id in scene.scenario.nodes


def venue_ref_of(venue: TwinVenue) -> object:
    from wsim.contracts import TwinVenueRef

    return TwinVenueRef(
        venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
    )


def test_a_scene_built_twice_has_one_digest() -> None:
    assert sha256_canonical(build_high_speed_scenario()) == sha256_canonical(
        build_high_speed_scenario()
    )
    assert sha256_canonical(build_campus_binjiang_scenario()) == sha256_canonical(
        build_campus_binjiang_scenario()
    )


# -- 滨江科创园 -------------------------------------------------------------


def test_binjiang_has_five_rooftop_base_stations_a_core_and_200_terminals_of_three_kinds(
    venues: Mapping[str, TwinVenue],
) -> None:
    """The park's network is five base stations on the reference page's five sites, a core gateway
    on the roof of the central site, and 200 terminals. The stations carry the park's cells and
    hand what they receive to the core."""
    spec = build_campus_binjiang_scenario()
    by_role = roles(spec)

    assert by_role[NodeRole.RELAY] == [f"bs-{index}" for index in range(5)]
    assert by_role[NodeRole.GATEWAY] == ["core"]
    assert len(by_role[NodeRole.TERMINAL]) == 200
    assert types(spec) == Counter(
        {"pedestrian": 144, "vehicle": 32, "fixed_camera": 24, "base_station": 5, "core_gateway": 1}
    )

    # Each station stands on one of the reference page's five sites: at the site's own place over
    # the footprint of the core building the site names, on a mast 4 m above that roof.
    document = reference_document()
    roofs = {obstacle.obstacle_id: obstacle for obstacle in venues["campus-binjiang"].obstacles}
    for index, site in enumerate(document["sites"]):
        station = spec.nodes[f"bs-{index}"]
        roof = roofs[site["roof"]]
        x, y, z = station.position_m
        assert (x, y) == (float(site["x"]), float(-site["z"]))
        assert abs(roof.position_m[0] - x) <= roof.size_m[0] / 2, site["id"]
        assert abs(roof.position_m[1] - y) <= roof.size_m[1] / 2, site["id"]
        roof_top = roof.position_m[2] + roof.size_m[2] / 2
        assert abs(z - roof_top - 4.0) < 1e-9, site["id"]
        assert station.metadata == {"terminal_type": "base_station", "district": site["district"]}

    # The core stands on the roof of the central site, under the mast of the station there.
    core, central = spec.nodes["core"], spec.nodes["bs-2"]
    assert core.metadata == {"terminal_type": "core_gateway", "district": "中央创新区"}
    assert core.position_m[:2] == central.position_m[:2]
    assert central.metadata["district"] == "中央创新区"
    assert abs(core.position_m[2] - (central.position_m[2] - 4.0)) < 1e-9


def point_along(waypoints: Sequence[tuple[float, float, float]], share: float) -> tuple[float, ...]:
    """The point ``share`` of the way round a closed path, measured the way the reference page
    measures it: along its points in order and back to the first."""
    corners = [*waypoints, waypoints[0]]
    total = sum(math.dist(start, end) for start, end in zip(corners, corners[1:], strict=False))
    remaining = share * total
    for start, end in zip(corners, corners[1:], strict=False):
        length = math.dist(start, end)
        if remaining <= length:
            return tuple(
                start[axis] + (end[axis] - start[axis]) * remaining / length for axis in range(3)
            )
        remaining -= length
    return tuple(corners[-1])


def test_binjiang_places_its_terminals_where_the_reference_page_starts_them(
    venues: Mapping[str, TwinVenue],
) -> None:
    """The page starts a walker or a car at its phase of the way round its route and a camera at
    its fixed point. The page measures the antenna of a walker or a car at 1.5 m and of a camera
    at 4.4 m. Each terminal keeps its route, its phase on it and its own speed in its
    ``metadata``, and a mover follows its route from where the page starts it."""
    document = reference_document()
    spec = build_campus_binjiang_scenario()
    routes = {venue_route.route_id: venue_route for venue_route in venues["campus-binjiang"].routes}
    prefixes = {"walk": "ped", "car": "veh", "cam": "cam"}
    numbered: Counter[str] = Counter()

    for user in document["users"]:
        kind = user["kind"]
        width = 3 if kind == "walk" else 2
        terminal_id = f"{prefixes[kind]}-{numbered[kind]:0{width}d}"
        numbered[kind] += 1
        terminal = spec.nodes[terminal_id]

        if kind == "cam":
            assert terminal.profile_id == "bj-camera"
            assert terminal.position_m == (float(user["xy"][0]), float(-user["xy"][1]), 4.4)
            assert terminal.metadata == {"terminal_type": "fixed_camera"}
            continue

        route_id = document["routes"][user["route"]]["id"]
        expected = point_along(routes[route_id].waypoints_m, user["phase"])
        assert all(
            abs(got - want) < 1e-3
            for got, want in zip(terminal.position_m[:2], expected[:2], strict=True)
        ), terminal_id
        assert terminal.position_m[2] == 1.5
        assert terminal.metadata["route_id"] == route_id
        assert terminal.metadata["route_phase"] == str(user["phase"])
        assert terminal.metadata["speed_mps"] == str(user["speed"])
        assert terminal.metadata["terminal_type"] == ("pedestrian" if kind == "walk" else "vehicle")
        # A mover follows its route on a profile of its own, named for it.
        own = "pedestrian" if kind == "walk" else "vehicle"
        assert terminal.profile_id == f"bj-{own}-{terminal_id.split('-', 1)[1]}", terminal_id

    # Three terminals by the page's own numbers: its first walker, its first car and its first
    # camera.
    assert spec.nodes["ped-000"].position_m[:2] == (-253.0, 244.926)
    assert spec.nodes["veh-00"].position_m[:2] == (402.2, 165.099)
    assert spec.nodes["cam-00"].position_m == (-378.0, 273.0, 4.4)
    assert spec.nodes["cam-23"].position_m == (203.0, -273.0, 4.4)
    assert (numbered["walk"], numbered["car"], numbered["cam"]) == (144, 32, 24)


def mobility_of(spec: ScenarioSpec, terminal_id: str) -> Any:
    """The engine's mobility of one terminal, built from its profile as the engine builds it."""
    profile = spec.node_profiles[spec.nodes[terminal_id].profile_id]
    return build_mobility(profile.mobility)


def places_over_run(spec: ScenarioSpec, terminal_id: str, samples: int) -> list[tuple[float, ...]]:
    """Where a terminal stands at ``samples`` instants spread evenly over the run, its last
    included, by the engine's own mobility."""
    origin = np.asarray(spec.nodes[terminal_id].position_m, dtype=np.float64)
    mobility = mobility_of(spec, terminal_id)
    return [
        tuple(
            float(value) for value in mobility.position_m(origin, spec.duration_s * step / samples)
        )
        for step in range(samples + 1)
    ]


def distance_to_route(place: Sequence[float], waypoints: Sequence[Sequence[float]]) -> float:
    """How far a point stands from the closed path through ``waypoints``, in metres."""
    corners = [*waypoints, waypoints[0]]
    px, py = place[0], place[1]
    distances = []
    for start, end in zip(corners, corners[1:], strict=False):
        dx, dy = end[0] - start[0], end[1] - start[1]
        squared = dx * dx + dy * dy
        share = (
            0.0
            if squared == 0
            else max(0.0, min(1.0, ((px - start[0]) * dx + (py - start[1]) * dy) / squared))
        )
        distances.append(math.hypot(px - (start[0] + share * dx), py - (start[1] + share * dy)))
    return min(distances)


def test_binjiang_pedestrians_and_vehicles_go_round_the_page_s_routes_at_their_own_speeds(
    venues: Mapping[str, TwinVenue],
) -> None:
    """Every pedestrian walks its loop and every vehicle drives its ring by the engine's waypoint
    mobility: a closed loop that starts where the page starts the terminal, travelled at the
    speed the page gives it. Each mover stays on its route, at the height the page measures it,
    and comes back to where it began after one turn of its loop."""
    document = reference_document()
    spec = build_campus_binjiang_scenario()
    routes = {
        venue_route.route_id: venue_route.waypoints_m
        for venue_route in venues["campus-binjiang"].routes
    }

    walkers = sorted(
        node_id
        for node_id in spec.nodes
        if spec.nodes[node_id].metadata["terminal_type"] == "pedestrian"
    )
    cars = sorted(
        node_id
        for node_id in spec.nodes
        if spec.nodes[node_id].metadata["terminal_type"] == "vehicle"
    )
    for terminal_id in (*walkers, *cars):
        mobility = spec.node_profiles[spec.nodes[terminal_id].profile_id].mobility
        assert mobility.type == "mob.waypoints.v1", terminal_id
        assert mobility.params["closed_loop"] is True, terminal_id

    # The speed of each mover is the page's own, by the page's order of its walkers and its cars.
    page_speeds = {
        kind: [float(user["speed"]) for user in document["users"] if user["kind"] == kind]
        for kind in ("walk", "car")
    }
    assert [mobility_of(spec, node_id).speed_mps for node_id in walkers] == page_speeds["walk"]
    assert [mobility_of(spec, node_id).speed_mps for node_id in cars] == page_speeds["car"]

    for terminal_id in (*walkers, *cars):
        node = spec.nodes[terminal_id]
        corners = np.asarray(spec.node_profiles[node.profile_id].mobility.params["waypoints_m"])
        legs = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
        turn_s = float(legs.sum()) / mobility_of(spec, terminal_id).speed_mps
        origin = np.asarray(node.position_m, dtype=np.float64)
        mobility = mobility_of(spec, terminal_id)
        back = mobility.position_m(origin, turn_s)
        assert np.linalg.norm(back - origin) < 1e-6, terminal_id
        for place in places_over_run(spec, terminal_id, 24):
            assert place[2] == 1.5, terminal_id
            assert distance_to_route(place, routes[node.metadata["route_id"]]) < 1e-3, terminal_id


def test_every_binjiang_terminal_starts_inside_the_park_and_stays_in_it(
    venues: Mapping[str, TwinVenue],
) -> None:
    """Every terminal stands inside the venue where the page starts it, and a pedestrian or a
    vehicle is inside it at every instant sampled over the run too. Each walker keeps its loop in
    its ``metadata``."""
    venue = venues["campus-binjiang"]
    spec = build_campus_binjiang_scenario()
    route_ids = {venue_route.route_id for venue_route in venue.routes}

    for node_id, node in spec.nodes.items():
        assert inside(venue, node.position_m), node_id
        mobility = spec.node_profiles[node.profile_id].mobility
        if node.metadata["terminal_type"] in ("vehicle", "pedestrian"):
            assert node.metadata["route_id"] in route_ids, node_id
            assert mobility.type == "mob.waypoints.v1", node_id
            assert all(inside(venue, place) for place in places_over_run(spec, node_id, 32)), (
                node_id
            )
        else:
            assert mobility.type == "mob.static.v1", node_id


def test_a_binjiang_vehicle_is_on_a_street_of_the_park_at_every_moment_of_the_run(
    venues: Mapping[str, TwinVenue],
) -> None:
    """A vehicle drives on the streets of the park and nowhere else: from the first second of the
    run to its last, each one stands over one of the venue's roads, so none of them crosses a
    block or passes through a building."""
    venue = venues["campus-binjiang"]
    spec = build_campus_binjiang_scenario()
    roads = [item for item in venue.scenery if item.kind == "road"]

    for terminal_id, terminal in spec.nodes.items():
        if terminal.metadata["terminal_type"] != "vehicle":
            continue
        for place in places_over_run(spec, terminal_id, 120):
            assert any(
                abs(place[0] - road.position_m[0]) <= road.size_m[0] / 2 + 1e-6
                and abs(place[1] - road.position_m[1]) <= road.size_m[1] / 2 + 1e-6
                for road in roads
            ), (terminal_id, place)


def test_a_binjiang_terminal_starts_with_its_nearest_station_and_may_be_handed_to_any_other() -> (
    None
):
    """A terminal's traffic ends at the park's core, and it reaches the core through whichever
    station serves it at the time. A camera is linked to the base station nearest to where it
    stands. A pedestrian or a vehicle is linked to all five stations, the one nearest to where the
    page starts it first — the engine takes the first of a terminal's links as the station that
    serves it when the run begins — so that the handover policy may move it to any other. Every
    station is joined to the core."""
    spec = build_campus_binjiang_scenario()
    stations = roles(spec)[NodeRole.RELAY]
    where = {station_id: spec.nodes[station_id].position_m for station_id in stations}
    backbones = {
        (link.src_node_id, link.dst_node_id)
        for link in spec.logical_links.values()
        if link.link_role is LinkRole.BACKBONE
    }
    assert backbones == {(station_id, "core") for station_id in stations}

    for terminal_id in roles(spec)[NodeRole.TERMINAL]:
        terminal = spec.nodes[terminal_id]
        own = sorted(uplinks(spec, terminal_id, set(stations)))
        nearest = min(
            stations,
            key=lambda station_id: (
                math.dist(terminal.position_m[:2], where[station_id][:2]),
                station_id,
            ),
        )
        assert spec.logical_links[own[0]].dst_node_id == nearest, terminal_id
        moves = terminal.metadata["terminal_type"] != "fixed_camera"
        linked = {spec.logical_links[link_id].dst_node_id for link_id in own}
        assert linked == (set(stations) if moves else {nearest}), terminal_id
        flows = [flow for flow in spec.traffic_flows.values() if flow.src_node_id == terminal_id]
        assert len(flows) == 1 and flows[0].dst_node_id == "core", terminal_id


def test_the_park_s_stations_grant_its_uplink_in_slots_of_fifty_blocks() -> None:
    """The access of the park is an uplink the stations grant: every station's access Radio
    Interface and every terminal's mount ``mac.ul_grant.v1``, the stations in slots of 5 ms and 50
    blocks, granted in turn, with the grids of the five stations staggered by a millisecond each.
    Each backhaul has a channel of its own into the core, which listens on five Radio Interfaces."""
    spec = build_campus_binjiang_scenario()
    stations = [f"bs-{index}" for index in range(5)]

    channels = set()
    for index, station in enumerate(stations):
        access, backhaul = spec.node_profiles[station_profile_id(index)].interfaces
        assert access.protocol_stack.type == "mac.ul_grant.v1"
        assert access.protocol_stack.params == {
            "slot_duration_s": 0.005,
            "total_prbs": 50,
            "scheduler": "rr",
            "slot_offset_s": index * 0.001,
        }
        assert (backhaul.interface_id, backhaul.protocol_stack.type) == ("rf1", "mac.tdma.v1")
        assert backhaul.protocol_stack.params["tx_slots"] == [0]
        assert backhaul.bandwidth_hz == 20e6
        channels.add(backhaul.band_center_hz)
        (link,) = [link for link in spec.logical_links.values() if link.src_node_id == station]
        assert link.dst_interface_id == f"rf{index}"
    assert len(channels) == 5
    core = spec.node_profiles["bj-core"].interfaces
    assert [interface.interface_id for interface in core] == [f"rf{index}" for index in range(5)]
    assert {interface.band_center_hz for interface in core} == channels
    assert all(interface.protocol_stack.params["tx_slots"] == [] for interface in core)
    for node_id, node in spec.nodes.items():
        if spec.node_profiles[node.profile_id].role is NodeRole.TERMINAL:
            (interface,) = spec.node_profiles[node.profile_id].interfaces
            assert interface.protocol_stack.type == "mac.ul_grant.v1", node_id
            assert interface.protocol_stack.params == {}, node_id


def test_the_park_is_built_at_three_load_levels_that_scale_every_terminal_s_traffic() -> None:
    """Each ``Load Level`` scales what every terminal sends by the park's factor for it, and the
    scenario states its level. The factors are chosen against the blocks the stations have: a
    station grants at most six packets in a slot of 5 ms."""
    rates = {"pedestrian": 1.0, "vehicle": 3.0, "fixed_camera": 4.0}
    for level in (LoadLevel.WITHIN_CAPACITY, LoadLevel.AT_THE_EDGE, LoadLevel.OVER_CAPACITY):
        spec = build_campus_binjiang_scenario(level)
        factor = LOAD_FACTOR[level]

        assert spec.load_level is level
        for flow in spec.traffic_flows.values():
            terminal = spec.nodes[flow.src_node_id]
            assert (
                flow.model.params["rate_pps"] == rates[terminal.metadata["terminal_type"]] * factor
            )
    assert set(LOAD_FACTOR.values()) == {2.0, 5.0, 12.0}
    # Within capacity is the default, and each level is shipped as a scene of its own.
    assert build_campus_binjiang_scenario().load_level is LoadLevel.WITHIN_CAPACITY
    assert [bundle.bundle_id for bundle in build_campus_binjiang_bundles()] == [
        "campus-binjiang-uplink-grant",
        "campus-binjiang-handover-at-the-edge",
        "campus-binjiang-handover-over-capacity",
    ]


def test_the_park_binds_the_a3_handover_policy_over_its_terminals() -> None:
    """Which station serves a terminal is decided while the run lasts: the park binds the engine's
    A3 policy, asked every 200 ms about every terminal of the park from its own measurements."""
    spec = build_campus_binjiang_scenario()

    (binding,) = spec.plugin_bindings.values()
    assert binding.plugin_id == "plugins_examples.handover_a3"
    assert binding.scope.roles == (NodeRole.TERMINAL,)
    assert binding.trigger is not None
    assert binding.trigger.kind is TriggerKind.PERIODIC
    assert binding.trigger.interval_ms == 200.0


# -- 小园区 -------------------------------------------------------------------


def test_the_small_campus_has_one_base_station_a_walking_pedestrian_and_a_fixed_terminal() -> None:
    spec = build_campus_small_scenario()

    assert roles(spec) == {
        NodeRole.GATEWAY: ["bs-1"],
        NodeRole.TERMINAL: ["pedestrian-a", "terminal-b"],
    }
    walking = spec.node_profiles[spec.nodes["pedestrian-a"].profile_id].mobility
    fixed = spec.node_profiles[spec.nodes["terminal-b"].profile_id].mobility
    assert walking.type == "mob.linear.v1"
    assert walking.params["velocity_mps"] == [1.4, 0.0, 0.0]
    assert fixed.type == "mob.static.v1"


# -- 实验室 --------------------------------------------------------------------


def test_the_lab_holds_six_tx_branches_and_two_robot_dogs() -> None:
    spec = build_lab_scenario()

    assert set(roles(spec)[NodeRole.GATEWAY]) == {
        "rru-live-1",
        "rru-live-2",
        "rru-3",
        "rru-4",
        "rru-5",
        "rru-6",
    }
    assert set(roles(spec)[NodeRole.TERMINAL]) == {"dog-01", "dog-02"}
    branch = spec.node_profiles[spec.nodes["rru-live-1"].profile_id]
    assert [interface.interface_id for interface in branch.interfaces] == ["rf0", "rf1"]


def test_the_lab_scene_holds_the_two_live_base_stations_its_venue_locks(
    venues: Mapping[str, TwinVenue],
) -> None:
    locked = venues["lab-studio"].site_boundary.locked_node_ids

    assert locked == ("rru-live-1", "rru-live-2")
    assert set(locked) <= set(build_lab_scenario().nodes)


def test_the_lab_scene_never_schedules_a_change_to_the_live_site(
    bundles: Mapping[str, TwinSceneBundle], venues: Mapping[str, TwinVenue]
) -> None:
    scene = bundles["lab-studio-patrol-marked-walks"]
    locked = set(venues["lab-studio"].site_boundary.locked_node_ids)
    changed = {action.target_id for action in scene.timeline_actions if action.kind != "sample"}

    assert {"move", "station_switch", "interference"} <= {
        action.kind for action in scene.timeline_actions
    }
    assert not changed & locked


def test_a_command_reaches_a_robot_dog_from_whichever_branch_sends_it() -> None:
    """Every branch is joined to every dog in both directions, so a dog served by one branch
    is still reached over the branches' own network by a command from another."""
    spec = build_lab_scenario()
    joined = {(link.src_node_id, link.dst_node_id) for link in spec.logical_links.values()}
    branches = roles(spec)[NodeRole.GATEWAY]

    for branch_id in branches:
        for dog_id in ("dog-01", "dog-02"):
            assert (branch_id, dog_id) in joined
            assert (dog_id, branch_id) in joined
    assert any(
        (source, target) in joined for source in branches for target in branches if source != target
    )


# -- 厂房 -----------------------------------------------------------------------


def test_the_factory_ships_five_sixty_second_demonstrations_over_one_hall(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    titles = [bundles[bundle_id].name.split("：", 1)[1] for bundle_id in FACTORY_DEMONSTRATIONS]

    assert titles == [
        "AGV 移动巡检",
        "无线场重构",
        "多路视频回传",
        "机器人协同控制",
        "基站协同调控",
    ]
    for bundle_id in FACTORY_DEMONSTRATIONS:
        scene = bundles[bundle_id]
        assert scene.scenario.duration_s == 60.0
        assert roles(scene.scenario) == {
            NodeRole.GATEWAY: ["bs-1", "bs-2"],
            NodeRole.TERMINAL: ["agv-01", "agv-02", "forklift-01"],
        }
        assert scene.venue.venue_id == "factory-demo"


def test_each_factory_demonstration_uses_the_instruments_of_its_own(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    def kinds(bundle_id: str) -> Counter[str]:
        return Counter(action.kind for action in bundles[bundle_id].timeline_actions)

    def flows(bundle_id: str) -> list[TrafficFlowSpec]:
        return list(bundles[bundle_id].scenario.traffic_flows.values())

    assert kinds("factory-demo-agv-inspection")["move"] >= 3
    assert kinds("factory-demo-field-reconstruction")["sample"] >= 6
    video = flows("factory-demo-video-backhaul")
    assert len(video) >= 8
    assert all(flow.packet_size_bytes >= 512 for flow in video)
    assert any(
        flow.src_node_id in {"bs-1", "bs-2"} for flow in flows("factory-demo-robot-coordination")
    )
    coordination = bundles["factory-demo-bs-coordination"]
    assert kinds("factory-demo-bs-coordination")["station_switch"] >= 2
    assert set(coordination.scenario.faults) == {"bs-2-outage"}


def test_every_factory_terminal_reaches_a_base_station_in_every_demonstration(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    for bundle_id in FACTORY_DEMONSTRATIONS:
        spec = bundles[bundle_id].scenario
        stations = set(roles(spec)[NodeRole.GATEWAY])

        for terminal_id in roles(spec)[NodeRole.TERMINAL]:
            assert uplinks(spec, terminal_id, stations), (bundle_id, terminal_id)


# -- 高速异构 -------------------------------------------------------------------


def test_the_high_speed_preset_holds_20_base_stations_1000_terminals_and_80_support_nodes() -> None:
    spec = build_high_speed_scenario()
    by_role = roles(spec)

    assert (BASE_STATION_COUNT, TERMINAL_COUNT, NODE_COUNT) == (20, 1000, 1100)
    assert (RELAY_COUNT, MONITOR_COUNT, JAMMER_COUNT) == (40, 30, 10)
    assert len(by_role[NodeRole.GATEWAY]) == BASE_STATION_COUNT
    assert len(by_role[NodeRole.TERMINAL]) == TERMINAL_COUNT
    assert len(by_role[NodeRole.RELAY]) == RELAY_COUNT
    assert len(by_role[NodeRole.PASSIVE_MONITOR]) == MONITOR_COUNT
    assert len(by_role[NodeRole.JAMMER]) == JAMMER_COUNT
    assert len(spec.nodes) == NODE_COUNT
    assert len(spec.jammers) == JAMMER_COUNT


def test_the_high_speed_terminals_are_pedestrians_vehicles_uavs_and_cameras() -> None:
    assert types(build_high_speed_scenario()) == Counter(
        {
            "vehicle": 500,
            "pedestrian": 300,
            "uav": 100,
            "fixed_camera": 100,
            "relay": RELAY_COUNT,
            "passive_monitor": MONITOR_COUNT,
            "jammer": JAMMER_COUNT,
            "base_station": BASE_STATION_COUNT,
        }
    )


def test_the_high_speed_support_nodes_are_dual_interface_relays_monitors_and_jammers() -> None:
    spec = build_high_speed_scenario()
    by_role = roles(spec)
    profiles = spec.node_profiles

    for relay_id in by_role[NodeRole.RELAY]:
        assert len(profiles[spec.nodes[relay_id].profile_id].interfaces) == 2
        assert len(spec.nodes[relay_id].subnet_ids) == 2
    for monitor_id in by_role[NodeRole.PASSIVE_MONITOR]:
        assert profiles[spec.nodes[monitor_id].profile_id].role is NodeRole.PASSIVE_MONITOR
    for jammer_id in by_role[NodeRole.JAMMER]:
        stack = profiles[spec.nodes[jammer_id].profile_id].interfaces[0].protocol_stack
        assert stack.type == "mac.tx_only.v1"
    waveforms = {jammer.waveform.type for jammer in spec.jammers.values()}
    assert waveforms == {"jammer.barrage.v1", "jammer.pulsed.v1"}


def test_the_high_speed_movers_stay_inside_the_corridor_for_the_whole_run(
    venues: Mapping[str, TwinVenue],
) -> None:
    venue = venues["high-speed-hetero"]
    spec = build_high_speed_scenario()

    movers = 0
    for node_id, node in spec.nodes.items():
        assert node.metadata["terminal_type"], node_id
        if spec.node_profiles[node.profile_id].mobility.type == "mob.linear.v1":
            movers += 1
            assert inside(venue, moves_to(spec, node_id, 60.0)), node_id
            # A mover keeps the route it will follow once the engine can track waypoints.
            assert node.metadata["route_id"] in {r.route_id for r in venue.routes}, node_id
    assert movers == VEHICLE_COUNT + UAV_COUNT


def test_every_high_speed_terminal_reaches_a_base_station_or_a_relay() -> None:
    spec = build_high_speed_scenario()
    by_role = roles(spec)
    stations = set(by_role[NodeRole.GATEWAY]) | set(by_role[NodeRole.RELAY])

    for terminal_id in by_role[NodeRole.TERMINAL]:
        assert uplinks(spec, terminal_id, stations), terminal_id
        assert any(flow.src_node_id == terminal_id for flow in spec.traffic_flows.values()), (
            terminal_id
        )
    for relay_id in by_role[NodeRole.RELAY]:
        assert uplinks(spec, relay_id, set(by_role[NodeRole.GATEWAY])), relay_id


def test_a_moving_terminal_is_handed_on_from_station_to_station_as_it_passes_them() -> None:
    """Until the engine decides handovers itself, a terminal that moves sends to whichever
    base station is nearest at the moment: one flow per station, lasting exactly as long as
    that station is the nearest, so that the spans touch and never overlap."""
    spec = build_high_speed_scenario()
    spans = sorted(
        (flow.start_s, flow.stop_s, flow.dst_node_id)
        for flow in spec.traffic_flows.values()
        if flow.src_node_id == "ue-veh-000"
    )

    assert len(spans) == 10
    assert (spans[0][0], spans[-1][1]) == (0.0, 60.0)
    assert all(later[0] == earlier[1] for earlier, later in zip(spans, spans[1:], strict=False))
    # The train runs east, and the stations it is handed to run east with it.
    x_of = {station_id(index): station_x(index) for index in range(BASE_STATION_COUNT)}
    assert [x_of[station] for _, _, station in spans] == sorted(
        x_of[station] for _, _, station in spans
    )


def test_a_stationary_terminal_sends_to_one_station_for_the_whole_run() -> None:
    spec = build_high_speed_scenario()

    flows = [flow for flow in spec.traffic_flows.values() if flow.src_node_id == "ue-ped-000"]

    assert [(flow.dst_node_id, flow.start_s, flow.stop_s) for flow in flows] == [
        ("bs-00", 0.0, 60.0)
    ]


def test_every_high_speed_terminal_sends_traffic_and_nothing_else_does() -> None:
    by_role = roles(build_high_speed_scenario())
    senders = {flow.src_node_id for flow in build_high_speed_scenario().traffic_flows.values()}

    assert senders == set(by_role[NodeRole.TERMINAL])
