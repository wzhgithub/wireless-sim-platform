"""Seam S1 — the scenes the platform ships, compiled for the Python engine as it is today.

Every built-in scene is compiled with ``compile_scenario`` against the reference engine's
capability manifest, with no plugin and no materializer injected: nothing the platform ships
may need a primitive that does not exist yet. The structure of each network is written out
here from the design — what it holds, what moves, and that no ``Logical Link`` joins a Radio
Interface to itself.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence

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
    build_campus_binjiang_scenario,
    build_campus_small_scenario,
    build_lab_scenario,
)
from presets_examples.venues.campus_binjiang import DRIVE_SPEED_MPS, reference_document
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ModelSpecRef,
    NodeRole,
    ScenarioSpec,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    VenueSceneryItem,
    sha256_canonical,
)
from wsim.engine_ref import reference_capability_manifest

#: The ``Engine Primitive``s the Python engine provides in the wave these scenes are written.
PRIMITIVES_OF_THE_PYTHON_ENGINE = frozenset(
    {
        "mob.static.v1",
        "mob.linear.v1",
        "mob.waypoints.v1",
        "mac.tdma.v1",
        "mac.csma.v1",
        "mac.tx_only.v1",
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
    "campus-binjiang-riverfront",
    "campus-small-walk",
    "campus-walk",
    "lab-studio-patrol",
    "factory-demo-agv-inspection",
    "factory-demo-field-reconstruction",
    "factory-demo-video-backhaul",
    "factory-demo-robot-coordination",
    "factory-demo-bs-coordination",
    "high-speed-hetero",
)

FACTORY_DEMONSTRATIONS = BUNDLE_IDS[4:9]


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


def test_ten_scenes_are_shipped_for_the_six_venues(
    bundles: Mapping[str, TwinSceneBundle],
) -> None:
    assert list(bundles) == list(BUNDLE_IDS)
    assert [bundle.venue.venue_id for bundle in bundles.values()] == [
        "campus-binjiang",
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

    plan = compile_scenario(scene.scenario, reference_capability_manifest())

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

        assert {slot.type for slot in slots} <= PRIMITIVES_OF_THE_PYTHON_ENGINE, scene.bundle_id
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


def test_binjiang_has_five_rooftop_base_stations_and_200_terminals_of_three_kinds(
    venues: Mapping[str, TwinVenue],
) -> None:
    spec = build_campus_binjiang_scenario()
    by_role = roles(spec)

    assert len(by_role[NodeRole.GATEWAY]) == 5
    assert len(by_role[NodeRole.TERMINAL]) == 200
    assert types(spec) == Counter(
        {"pedestrian": 144, "vehicle": 32, "fixed_camera": 24, "base_station": 5}
    )

    # Each station stands on one of the reference page's five sites: at the site's own place over
    # the footprint of the core building the site names, on a mast 4 m above that roof.
    document = reference_document()
    roofs = {obstacle.obstacle_id: obstacle for obstacle in venues["campus-binjiang"].obstacles}
    assert by_role[NodeRole.GATEWAY] == [f"bs-{index}" for index in range(5)]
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
    at 4.4 m. Each terminal keeps the route it will follow, its phase on it and its own speed in
    its ``metadata``, for the day the engine follows waypoints."""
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

    # Three terminals by the page's own numbers: its first walker, its first car and its first
    # camera.
    assert spec.nodes["ped-000"].position_m[:2] == (-253.0, 244.926)
    assert spec.nodes["veh-00"].position_m[:2] == (402.2, 165.099)
    assert spec.nodes["cam-00"].position_m == (-378.0, 273.0, 4.4)
    assert spec.nodes["cam-23"].position_m == (203.0, -273.0, 4.4)
    assert (numbered["walk"], numbered["car"], numbered["cam"]) == (144, 32, 24)


def loop_heading(points: Sequence[Sequence[float]], phase: float) -> str:
    """Which way one of the page's loops runs at ``phase`` of the way round it, read from the
    page's own points: by the longer side of the step its phase falls on.

    The page rounds each corner of a loop with six short steps, so a phase can fall on a step that
    runs neither straight along a street nor across it; that step counts by its longer side.
    """
    corners = [*points, points[0]]
    total = sum(math.dist(start, end) for start, end in zip(corners, corners[1:], strict=False))
    remaining = phase * total
    for start, end in zip(corners, corners[1:], strict=False):
        if remaining <= math.dist(start, end):
            step_x = end[0] - start[0]
            step_north = start[1] - end[1]
            if abs(step_north) > abs(step_x):
                return "north" if step_north > 0 else "south"
            return "east" if step_x > 0 else "west"
        remaining -= math.dist(start, end)
    raise AssertionError(f"the phase {phase} falls beyond the end of its loop")


def seconds_over(
    start: Sequence[float], velocity: Sequence[float], road: VenueSceneryItem, duration_s: float
) -> tuple[float, float] | None:
    """The seconds of the run, from 0 to ``duration_s``, in which a terminal that leaves ``start``
    at ``velocity`` stands over the rectangle of a road; none if it never does."""
    low, high = 0.0, duration_s
    for axis, across in ((0, road.size_m[0]), (1, road.size_m[1])):
        if velocity[axis] == 0.0:
            if abs(start[axis] - road.position_m[axis]) > across / 2:
                return None
            continue
        edges = sorted(
            (road.position_m[axis] + side * across / 2 - start[axis]) / velocity[axis]
            for side in (-1.0, 1.0)
        )
        low, high = max(low, edges[0]), min(high, edges[1])
    return None if low > high else (low, high)


def test_binjiang_drives_a_vehicle_only_where_its_loop_runs_east_or_west() -> None:
    """The vehicles do not follow the page's loops yet. Until the engine does, a vehicle whose loop
    runs east or west where the page starts it drives that way along its street, in a straight line
    at the park's speed limit. One whose loop runs north or south there stands where the page
    starts it, as a pedestrian does: a straight line north or south from there runs on past the
    corner where its loop turns. Each keeps the way its loop runs in ``direction``, and its route,
    its phase on it and its own speed beside it."""
    document = reference_document()
    spec = build_campus_binjiang_scenario()
    numbered: Counter[str] = Counter()
    driving: Counter[str] = Counter()

    for user in document["users"]:
        if user["kind"] != "car":
            continue
        route = document["routes"][user["route"]]
        way = loop_heading(route["points"], user["phase"])
        terminal_id = f"veh-{numbered['car']:02d}"
        numbered["car"] += 1
        terminal = spec.nodes[terminal_id]
        mobility = spec.node_profiles[terminal.profile_id].mobility

        assert terminal.metadata["direction"] == way, terminal_id
        assert terminal.metadata["route_id"] == route["id"]
        assert terminal.metadata["terminal_type"] == "vehicle"
        if way in ("east", "west"):
            driving[way] += 1
            assert terminal.profile_id == f"bj-vehicle-{way}", terminal_id
            assert mobility.type == "mob.linear.v1", terminal_id
            eastward = DRIVE_SPEED_MPS if way == "east" else -DRIVE_SPEED_MPS
            assert mobility.params["velocity_mps"] == pytest.approx([eastward, 0.0, 0.0])
        else:
            assert terminal.profile_id == "bj-vehicle-standing", terminal_id
            assert mobility.type == "mob.static.v1", terminal_id

    # Of the page's 32 vehicles, 20 start on a stretch of their loop that runs east or west — 9
    # east and 11 west — and 12, on one that runs north or south.
    assert (numbered["car"], driving) == (32, Counter({"west": 11, "east": 9}))

    # Three by the page's own numbers. The first car stands on the first loop's eastern side,
    # 165.1 m north of the loop's middle, where the loop runs south; the second drives west along
    # the loop's southern side, 2.2 m off the line of its street; and the eleventh, which starts
    # on the third loop's western side, stands still instead of driving east across the block.
    assert (spec.nodes["veh-00"].metadata["direction"], spec.nodes["veh-00"].position_m) == (
        "south",
        (402.2, 165.099, 1.5),
    )
    assert (spec.nodes["veh-01"].metadata["direction"], spec.nodes["veh-01"].position_m) == (
        "west",
        (-205.011, -290.2, 1.5),
    )
    assert spec.nodes["veh-10"].metadata["direction"] == "north"
    assert spec.node_profiles[spec.nodes["veh-10"].profile_id].mobility.type == "mob.static.v1"


def test_every_binjiang_terminal_starts_inside_the_park_and_stays_in_it(
    venues: Mapping[str, TwinVenue],
) -> None:
    """Every terminal stands inside the venue where the page starts it, and a vehicle that drives
    is inside it at the end of the run too. The pedestrians and the cameras stand still; each
    walker keeps the loop it will follow in its ``metadata``."""
    venue = venues["campus-binjiang"]
    spec = build_campus_binjiang_scenario()
    route_ids = {venue_route.route_id for venue_route in venue.routes}

    for node_id, node in spec.nodes.items():
        assert inside(venue, node.position_m), node_id
        mobility = spec.node_profiles[node.profile_id].mobility
        if node.metadata["terminal_type"] in ("vehicle", "pedestrian"):
            assert node.metadata["route_id"] in route_ids, node_id
        if node.metadata["terminal_type"] != "vehicle":
            assert mobility.type == "mob.static.v1", node_id
        elif mobility.type == "mob.linear.v1":
            assert inside(venue, moves_to(spec, node_id, spec.duration_s)), node_id


def test_a_binjiang_vehicle_is_on_a_street_of_the_park_at_every_moment_of_the_run(
    venues: Mapping[str, TwinVenue],
) -> None:
    """A vehicle drives on the streets of the park and nowhere else: from the first second of the
    run to its last, each one stands over one of the venue's roads, so none of them crosses a
    block or passes through a building."""
    venue = venues["campus-binjiang"]
    spec = build_campus_binjiang_scenario()
    roads = [item for item in venue.scenery if item.kind == "road"]
    duration_s = spec.duration_s

    for terminal_id, terminal in spec.nodes.items():
        if terminal.metadata["terminal_type"] != "vehicle":
            continue
        velocity = spec.node_profiles[terminal.profile_id].mobility.params.get("velocity_mps") or [
            0.0,
            0.0,
            0.0,
        ]
        spans = sorted(
            span
            for span in (
                seconds_over(terminal.position_m, velocity, road, duration_s) for road in roads
            )
            if span is not None
        )
        # The spans over the roads, joined end to end, reach from the start of the run to its end.
        reached = 0.0
        for low, high in spans:
            assert low <= reached + 1e-9, (terminal_id, low, reached)
            reached = max(reached, high)
        assert reached == pytest.approx(duration_s), terminal_id


def test_every_binjiang_terminal_sends_its_traffic_to_the_base_station_nearest_it() -> None:
    """A terminal sends to the base station nearest to where it stands; a vehicle that drives in
    a straight line sends to the one nearest the middle of the road it covers during the run."""
    spec = build_campus_binjiang_scenario()
    by_role = roles(spec)
    stations = {
        station_id: spec.nodes[station_id].position_m for station_id in by_role[NodeRole.GATEWAY]
    }

    for terminal_id in by_role[NodeRole.TERMINAL]:
        flows = [flow for flow in spec.traffic_flows.values() if flow.src_node_id == terminal_id]
        assert len(flows) == 1 and flows[0].dst_node_id in stations, terminal_id
        assert len(uplinks(spec, terminal_id, set(stations))) == 1, terminal_id

        mobility = spec.node_profiles[spec.nodes[terminal_id].profile_id].mobility
        velocity = mobility.params.get("velocity_mps", [0.0, 0.0, 0.0])
        x, y, z = spec.nodes[terminal_id].position_m
        heard_from = (x + velocity[0] * 30.0, y + velocity[1] * 30.0, z)
        nearest_station = min(
            stations,
            key=lambda station_id: (
                math.dist(heard_from[:2], stations[station_id][:2]),
                station_id,
            ),
        )
        assert flows[0].dst_node_id == nearest_station, terminal_id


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
    scene = bundles["lab-studio-patrol"]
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
