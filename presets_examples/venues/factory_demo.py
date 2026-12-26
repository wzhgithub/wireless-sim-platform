"""厂房 — the factory hall, and the five sixty-second demonstrations made in it.

The hall is 120 m by 72 m: three rows of machines, racks along the north wall, columns down
its length, a control room and a shielded cage, with aisles an AGV can drive along. Two base
stations hang from the roof over the middle of the hall. Two AGVs work the aisles and a
forklift crosses them, and when it does it comes between an AGV and its base station.

Five scenes come with the hall, one for each of the demonstrations:

* ``factory-demo-agv-inspection`` — AGV 移动巡检: the AGVs are sent along their routes;
* ``factory-demo-field-reconstruction`` — 无线场重构: the field is read again and again as the
  AGVs move, which is what a reconstruction is fitted to;
* ``factory-demo-video-backhaul`` — 多路视频回传: each AGV sends four video streams at once,
  while the forklift crosses;
* ``factory-demo-robot-coordination`` — 机器人协同控制: both AGVs are commanded and answer;
* ``factory-demo-bs-coordination`` — 基站协同调控: one base station is taken off the air for
  twenty seconds and the other carries the hall.

Each scene is the same hall with another script: the timeline actions say what happens when,
and whatever the engine can already do — a base station going off the air — is in the
scenario too, so a run of the scene today shows it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from presets_examples.venues._common import (
    Band,
    Position,
    access_pair,
    base_station_radio,
    building,
    column,
    flow,
    link,
    model,
    node,
    profile,
    radio,
    ring,
    route,
    scenario,
    scenery,
    straight_line,
)
from wsim.contracts import (
    BindingMap,
    ControlScope,
    FaultSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    NodeProfile,
    NodeRole,
    ScenarioSpec,
    SiteBoundaryConfig,
    TimelineAction,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueCoordinateSystem,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
    sha256_canonical,
)
from wsim.contracts.twin import TimelineActionKind

VENUE_ID = "factory-demo"
VENUE_NAME = "厂房"
VENUE_VERSION = "1.0.0"
SEED = 42

#: Every demonstration lasts a minute, which is six hundred statistics windows of 100 ms.
DURATION_S = 60.0

BOUNDS_M: tuple[float, float, float, float, float, float] = (0.0, 120.0, 0.0, 72.0, 0.0, 12.0)

#: Band n78, as one 20 MHz block of it. The access frame is short enough for an AGV to send
#: its video streams in turn: fifty transmit slots a second for each Radio Interface.
ACCESS_BAND: Band = (3.5e9, 20e6)
BACKBONE_BAND: Band = (5.8e9, 40e6)
ACCESS_TDMA: Mapping[str, float] = {"frame_duration_s": 0.02, "slots_per_frame": 16}
BACKBONE_CSMA: Mapping[str, float] = {"contention_window_slots": 31}

BASE_STATION_IDS: tuple[str, str] = ("bs-1", "bs-2")
AGV_IDS: tuple[str, str] = ("agv-01", "agv-02")
FORKLIFT_ID = "forklift-01"

#: The aisles the AGVs drive along, and the loop each of them patrols.
_AGV_LOOP: tuple[Position, ...] = ring(10.0, 27.0, 110.0, 45.0, 0.3)
AGV_ROUTES: Mapping[str, tuple[str, tuple[Position, ...]]] = {
    "agv-01": ("agv-patrol-1", _AGV_LOOP),
    "agv-02": ("agv-patrol-2", ring(62.0, 27.0, 110.0, 45.0, 0.3)),
}
_FORKLIFT_PATH: tuple[Position, ...] = ((58.0, 62.0, 1.2), (58.0, 6.0, 1.2))

#: Where each vehicle stands when the run begins, and how it moves until the engine can
#: follow waypoints: along the first side of its route, at the speed of that route.
AGV_SPEED_MPS = 1.0
FORKLIFT_SPEED_MPS = 0.9
_VEHICLES: Mapping[str, tuple[str, Position, Position, Mapping[str, str]]] = {
    # node_id: profile_id, where it starts, its velocity, and what it is
    "agv-01": (
        "f-agv-east",
        (14.0, 27.0, 0.3),
        (AGV_SPEED_MPS, 0.0, 0.0),
        {"terminal_type": "agv", "route_id": "agv-patrol-1", "speed_mps": str(AGV_SPEED_MPS)},
    ),
    "agv-02": (
        "f-agv-west",
        (106.0, 45.0, 0.3),
        (-AGV_SPEED_MPS, 0.0, 0.0),
        {"terminal_type": "agv", "route_id": "agv-patrol-2", "speed_mps": str(AGV_SPEED_MPS)},
    ),
    "forklift-01": (
        "f-forklift",
        _FORKLIFT_PATH[0],
        (0.0, -FORKLIFT_SPEED_MPS, 0.0),
        {
            "terminal_type": "forklift",
            "route_id": "forklift-route",
            "speed_mps": str(FORKLIFT_SPEED_MPS),
        },
    ),
}


# -- the hall --------------------------------------------------------------------


def hall_obstacles() -> tuple[VenueObstacle, ...]:
    """What stands in the hall: machines, racks, columns, a control room and a shielded cage."""
    machines = tuple(
        building(
            f"machine-{row}-{index}",
            f"{row}侧 {index + 1} 号机床",
            x,
            y,
            8.0,
            3.0,
            2.6,
            material="metal",
            attenuation_db=15.0,
        )
        for row, y in (("south", 12.0), ("middle", 36.0), ("north", 60.0))
        for index, x in enumerate((22.0, 46.0, 70.0, 94.0))
    )
    racks = tuple(
        building(
            f"rack-{index}",
            f"{index + 1} 号料架",
            x,
            69.0,
            20.0,
            2.4,
            6.0,
            material="metal",
            attenuation_db=12.0,
        )
        for index, x in enumerate((15.0, 45.0, 75.0, 105.0))
    )
    columns = tuple(
        column(f"column-{index}", f"{index + 1} 号立柱", x, y, 0.6, 12.0, attenuation_db=12.0)
        for index, (x, y) in enumerate(
            (
                (34.0, 21.0),
                (60.0, 21.0),
                (86.0, 21.0),
                (34.0, 51.0),
                (60.0, 51.0),
                (86.0, 51.0),
            )
        )
    )
    return (
        *machines,
        *racks,
        *columns,
        building("control-room", "控制室", 110.0, 8.0, 14.0, 10.0, 3.2, attenuation_db=14.0),
        building(
            "test-cage",
            "屏蔽测试笼",
            6.0,
            62.0,
            10.0,
            8.0,
            4.0,
            material="metal",
            attenuation_db=25.0,
        ),
        building(
            "conveyor", "输送线", 60.0, 64.0, 60.0, 2.0, 1.6, material="metal", attenuation_db=10.0
        ),
    )


def _scenery() -> tuple[VenueSceneryItem, ...]:
    aisles = (
        scenery(
            "aisle-south", "road", "南AGV通道", position=(60.0, 27.0, 0.0), size=(120.0, 4.0, 0.0)
        ),
        scenery(
            "aisle-north", "road", "北AGV通道", position=(60.0, 45.0, 0.0), size=(120.0, 4.0, 0.0)
        ),
        scenery(
            "aisle-west", "road", "西侧通道", position=(10.0, 36.0, 0.0), size=(4.0, 72.0, 0.0)
        ),
        scenery(
            "aisle-east", "road", "东侧通道", position=(110.0, 36.0, 0.0), size=(4.0, 72.0, 0.0)
        ),
        scenery(
            "aisle-forklift",
            "road",
            "叉车横通道",
            position=(58.0, 36.0, 0.0),
            size=(4.0, 72.0, 0.0),
        ),
    )
    zones = (
        scenery(
            "zone-loading", "green", "上料区", position=(15.0, 62.0, 0.0), size=(12.0, 8.0, 0.0)
        ),
        scenery("zone-safety", "green", "安全区", position=(60.0, 6.0, 0.0), size=(24.0, 6.0, 0.0)),
    )
    labels = (
        scenery("label-hall", "label", "厂房", position=(60.0, 1.0, 0.0)),
        scenery("label-control-room", "label", "控制室", position=(110.0, 14.0, 0.0)),
    )
    return (*aisles, *zones, *labels)


def hall_routes() -> tuple[VenueRoute, ...]:
    return (
        *(
            route(
                route_id, f"{agv_id} 的巡检路线", corners, closed_loop=True, speed_mps=AGV_SPEED_MPS
            )
            for agv_id, (route_id, corners) in AGV_ROUTES.items()
        ),
        route("forklift-route", "叉车横穿路线", _FORKLIFT_PATH, speed_mps=FORKLIFT_SPEED_MPS),
    )


def build_factory_venue() -> TwinVenue:
    """The factory hall: its bounds, what stands in it, its aisles and the vehicles' routes."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.FACTORY,
        seed=SEED,
        description="A factory hall of 120 m by 72 m with two base stations, two AGVs and a"
        " forklift that crosses their aisles.",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="The hall's south-west corner is (0, 0); x runs along its 120 m wall."
        ),
        obstacles=hall_obstacles(),
        scenery=_scenery(),
        routes=hall_routes(),
        site_boundary=SiteBoundaryConfig(),
    )


# -- the network ----------------------------------------------------------------


def factory_profiles() -> dict[str, NodeProfile]:
    """Two base stations joined by a backbone, an AGV for each direction of the aisles, and a
    forklift. A vehicle moves in a straight line until the engine can follow waypoints."""
    return {
        "f-base-station": profile(
            "f-base-station",
            NodeRole.GATEWAY,
            base_station_radio("rf0", ACCESS_BAND, tx_power_dbm=30.0, **ACCESS_TDMA),
            radio(
                "rf1", BACKBONE_BAND, tx_power_dbm=30.0, mac="mac.csma.v1", mac_params=BACKBONE_CSMA
            ),
        ),
        "f-agv-east": profile(
            "f-agv-east",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=20.0, mac_params=ACCESS_TDMA),
            mobility=straight_line((AGV_SPEED_MPS, 0.0, 0.0)),
        ),
        "f-agv-west": profile(
            "f-agv-west",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=20.0, mac_params=ACCESS_TDMA),
            mobility=straight_line((-AGV_SPEED_MPS, 0.0, 0.0)),
        ),
        "f-forklift": profile(
            "f-forklift",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=20.0, mac_params=ACCESS_TDMA),
            mobility=straight_line((0.0, -FORKLIFT_SPEED_MPS, 0.0)),
        ),
    }


def vehicle_nodes() -> tuple[HeterogeneousNodeSpec, ...]:
    """The two AGVs and the forklift, standing where each starts the run."""
    return tuple(
        node(node_id, profile_id, start, "f-access", metadata=metadata)
        for node_id, (profile_id, start, _, metadata) in _VEHICLES.items()
    )


def hall_links() -> tuple[LogicalLinkSpec, ...]:
    """Every AGV may be served by either base station; the forklift reports to the first; and
    the two base stations are joined."""
    links: list[LogicalLinkSpec] = []
    for agv_id in AGV_IDS:
        for station_id in BASE_STATION_IDS:
            links += access_pair(agv_id, station_id)
    links += access_pair(FORKLIFT_ID, "bs-1")
    for here, there in (("bs-1", "bs-2"), ("bs-2", "bs-1")):
        links.append(
            link(
                f"{here}-{there}-backbone",
                here,
                there,
                src_interface="rf1",
                dst_interface="rf1",
                role=LinkRole.BACKBONE,
            )
        )
    return tuple(links)


def base_station_nodes() -> tuple[HeterogeneousNodeSpec, ...]:
    """The two base stations, hanging from the roof over the middle of the hall."""
    return (
        node(
            "bs-1",
            "f-base-station",
            (40.0, 36.0, 10.5),
            "f-access",
            "f-backbone",
            metadata={"terminal_type": "base_station"},
        ),
        node(
            "bs-2",
            "f-base-station",
            (80.0, 36.0, 10.5),
            "f-access",
            "f-backbone",
            metadata={"terminal_type": "base_station"},
        ),
    )


# -- the five demonstrations ------------------------------------------------------


#: The five demonstrations, by the id of their scene and the name they go by.
FACTORY_DEMONSTRATIONS: tuple[tuple[str, str], ...] = (
    ("factory-demo-agv-inspection", "AGV 移动巡检"),
    ("factory-demo-field-reconstruction", "无线场重构"),
    ("factory-demo-video-backhaul", "多路视频回传"),
    ("factory-demo-robot-coordination", "机器人协同控制"),
    ("factory-demo-bs-coordination", "基站协同调控"),
)

_BINDING = BindingMap(
    raw_to_node_id={"AGV-01": "agv-01", "AGV-02": "agv-02", "FL-01": "forklift-01"},
    raw_to_interface_id={"rf": "rf0"},
    raw_time_origin_iso="2026-11-20T08:00:00.000Z",
)


def _action(
    action_id: str, kind: TimelineActionKind, at_s: float, target_id: str, **params: object
) -> TimelineAction:
    return TimelineAction(
        action_id=action_id,
        kind=kind,
        at_s=at_s,
        target_id=target_id,
        params=params,
    )


def _telemetry(packet_size_bytes: int = 256) -> tuple[TrafficFlowSpec, ...]:
    """Each vehicle's steady report: where it is and how it is."""
    return (
        flow(
            "agv-01-up",
            "agv-01",
            "bs-1",
            rate_pps=2.0,
            stop_s=DURATION_S,
            packet_size_bytes=packet_size_bytes,
        ),
        flow(
            "agv-02-up",
            "agv-02",
            "bs-2",
            rate_pps=2.0,
            stop_s=DURATION_S,
            packet_size_bytes=packet_size_bytes,
        ),
        flow(
            "forklift-01-up",
            FORKLIFT_ID,
            "bs-1",
            rate_pps=1.0,
            stop_s=DURATION_S,
            packet_size_bytes=packet_size_bytes,
        ),
    )


def _video(streams_per_agv: int, rate_pps: float) -> tuple[TrafficFlowSpec, ...]:
    """Video from a camera on each AGV, several streams at once."""
    return tuple(
        flow(
            f"{agv_id}-video-{index}",
            agv_id,
            station_id,
            rate_pps=rate_pps,
            stop_s=DURATION_S,
            packet_size_bytes=512,
        )
        for agv_id, station_id in (("agv-01", "bs-1"), ("agv-02", "bs-2"))
        for index in range(1, streams_per_agv + 1)
    )


def _commands() -> tuple[TrafficFlowSpec, ...]:
    """Both AGVs commanded from the hall's base stations, and answering each command."""
    return (
        flow("bs-1-command", "bs-1", "agv-01", rate_pps=10.0, stop_s=DURATION_S),
        flow("bs-2-command", "bs-2", "agv-02", rate_pps=10.0, stop_s=DURATION_S),
        flow("agv-01-status", "agv-01", "bs-1", rate_pps=5.0, stop_s=DURATION_S),
        flow("agv-02-status", "agv-02", "bs-2", rate_pps=5.0, stop_s=DURATION_S),
    )


def _factory_scenario(
    scenario_id: str,
    *,
    flows: Sequence[TrafficFlowSpec],
    faults: Mapping[str, FaultSpec] | None = None,
) -> ScenarioSpec:
    """The hall's network, with the traffic and the faults of one demonstration."""
    return scenario(
        scenario_id,
        duration_s=DURATION_S,
        path_loss_exponent=2.6,
        profiles=factory_profiles().values(),
        nodes=(*base_station_nodes(), *vehicle_nodes()),
        links=hall_links(),
        flows=flows,
        base_seed=SEED,
        faults=faults,
    )


def _inspection() -> tuple[ScenarioSpec, tuple[TimelineAction, ...], str]:
    timeline = (
        _action("move-agv-01-10", "move", 10.0, "agv-01", route_id="agv-patrol-1"),
        _action("move-agv-02-25", "move", 25.0, "agv-02", route_id="agv-patrol-2"),
        _action(
            "move-agv-01-40", "move", 40.0, "agv-01", route_id="agv-patrol-1", waypoint_index=3
        ),
        _action("sample-agv-01-50", "sample", 50.0, "agv-01", metric="queue_depth"),
    )
    story = "Both AGVs are sent along their routes and report where they are as they go."
    return _factory_scenario("factory-demo-agv-inspection", flows=_telemetry()), timeline, story


def _field_reconstruction() -> tuple[ScenarioSpec, tuple[TimelineAction, ...], str]:
    timeline = tuple(
        _action(f"sample-{agv_id}-{at_s:02d}", "sample", float(at_s), agv_id, metric="rsrp_dbm")
        for at_s, agv_id in (
            (5, "agv-01"),
            (15, "agv-02"),
            (25, "agv-01"),
            (35, "agv-02"),
            (45, "agv-01"),
            (55, "agv-02"),
        )
    )
    story = (
        "The field is read wherever the AGVs stand, again and again as they move: the samples"
        " a reconstruction of the hall's field is fitted to."
    )
    return (
        _factory_scenario("factory-demo-field-reconstruction", flows=_telemetry()),
        timeline,
        story,
    )


def _video_backhaul() -> tuple[ScenarioSpec, tuple[TimelineAction, ...], str]:
    timeline = (
        _action("move-forklift-15", "move", 15.0, FORKLIFT_ID, route_id="forklift-route"),
        _action("sample-agv-01-25", "sample", 25.0, "agv-01", metric="effective_throughput_mbps"),
        _action("sample-agv-02-40", "sample", 40.0, "agv-02", metric="effective_throughput_mbps"),
    )
    story = (
        "Each AGV sends four video streams at once. The forklift crosses their aisles and"
        " comes between an AGV and its base station."
    )
    flows = (*_video(streams_per_agv=4, rate_pps=10.0), *_telemetry(packet_size_bytes=512))
    return _factory_scenario("factory-demo-video-backhaul", flows=flows), timeline, story


def _robot_coordination() -> tuple[ScenarioSpec, tuple[TimelineAction, ...], str]:
    timeline = (
        _action("move-agv-01-10", "move", 10.0, "agv-01", route_id="agv-patrol-1"),
        _action("move-agv-02-10", "move", 10.0, "agv-02", route_id="agv-patrol-2"),
        _action(
            "move-agv-01-35", "move", 35.0, "agv-01", route_id="agv-patrol-1", waypoint_index=2
        ),
        _action(
            "move-agv-02-35", "move", 35.0, "agv-02", route_id="agv-patrol-2", waypoint_index=2
        ),
        _action("sample-agv-02-45", "sample", 45.0, "agv-02", metric="sinr_db"),
    )
    story = "Both AGVs are commanded at the same moments and answer, so that they work together."
    return _factory_scenario("factory-demo-robot-coordination", flows=_commands()), timeline, story


def _bs_coordination() -> tuple[ScenarioSpec, tuple[TimelineAction, ...], str]:
    timeline = (
        _action("bs-2-off-20", "station_switch", 20.0, "bs-2", on=False),
        _action("sample-agv-02-30", "sample", 30.0, "agv-02", metric="sinr_db"),
        _action("bs-2-on-40", "station_switch", 40.0, "bs-2", on=True),
    )
    story = (
        "The second base station is taken off the air for twenty seconds and the first"
        " carries the hall; then it is brought back."
    )
    faults = {
        "bs-2-outage": FaultSpec(
            fault_id="bs-2-outage",
            target_scope=ControlScope(node_ids=("bs-2",)),
            rule=model("fault.node_outage.v1", start_s=20.0, end_s=40.0),
        )
    }
    flows = (*_telemetry(), *_video(streams_per_agv=2, rate_pps=5.0))
    return (
        _factory_scenario("factory-demo-bs-coordination", flows=flows, faults=faults),
        timeline,
        story,
    )


_DEMONSTRATIONS = (
    _inspection,
    _field_reconstruction,
    _video_backhaul,
    _robot_coordination,
    _bs_coordination,
)


def build_factory_bundle(demonstration: int, venue: TwinVenue | None = None) -> TwinSceneBundle:
    """One of the five demonstrations of the hall, by its number counted from zero."""
    bundle_id, title = FACTORY_DEMONSTRATIONS[demonstration]
    venue = venue if venue is not None else build_factory_venue()
    spec, timeline, story = _DEMONSTRATIONS[demonstration]()
    return TwinSceneBundle(
        bundle_id=bundle_id,
        name=f"厂房：{title}",
        description=story,
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=spec,
        timeline_actions=timeline,
        binding_map=_BINDING,
    )


def build_factory_bundles(venue: TwinVenue | None = None) -> tuple[TwinSceneBundle, ...]:
    """The five demonstrations, in the order they are shown."""
    venue = venue if venue is not None else build_factory_venue()
    return tuple(build_factory_bundle(index, venue) for index in range(len(_DEMONSTRATIONS)))
