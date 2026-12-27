"""What the built-in venues and the high-speed preset are made of.

The builders under ``presets_examples`` assemble three kinds of thing: references to ``Engine
Primitive``s, ``Node Profile`` definitions and ``Logical Link``s for the scenario of a place,
and geometry for the venue itself. Nothing here reads a clock, a file or an unseeded random
generator, so a builder gives the same document on every host.

Only ``Engine Primitive``s the Python engine provides today are named, so every scene the
platform ships compiles as it is. A node that follows a route is therefore still in the
scene as a node that stands still or moves in a straight line; the route itself is kept in
the venue (``TwinVenue.routes``) and named in the node's ``metadata``, for the waypoint
mobility primitive to take over.

Numbers that come out of a trigonometric function or a random draw are rounded to a fixed
number of decimals by :func:`snap`: the last digit of such a number differs between platforms,
and a venue is stored under the digest of its content.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from wsim.contracts import (
    EnvironmentSpec,
    FaultSpec,
    HeterogeneousNodeSpec,
    InterferencePruningPolicy,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    RadioInterfaceSpec,
    ScenarioSpec,
    TrafficFlowSpec,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
)
from wsim.contracts.enums import LoadLevel
from wsim.contracts.twin import SceneryKind

#: The only primitive version the Python engine implements.
PRIMITIVE_VERSION = "1.0.0"

#: A Radio Interface band: its centre frequency and its bandwidth, in hertz.
Band = tuple[float, float]

#: A point in metres.
Position = tuple[float, float, float]

#: The antenna of a base station that serves the ground around it from a rooftop or a mast: a
#: wide pattern pointed straight down, 15 dBi at its peak, so a terminal is heard wherever it
#: stands in the cell.
BASE_STATION_ANTENNA: Mapping[str, Any] = {
    "pointing_el_deg": 90.0,
    "max_gain_db": 15.0,
    "beamwidth_3db_deg": 120.0,
    "front_to_back_db": 20.0,
}


def snap(value: float, digits: int = 3) -> float:
    """``value`` rounded to ``digits`` decimals, never as ``-0.0``."""
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


# -- the network of a place --------------------------------------------------------


def model(primitive: str, **params: Any) -> ModelSpecRef:
    """A reference to an ``Engine Primitive``, at the version the Python engine implements."""
    return ModelSpecRef(type=primitive, version=PRIMITIVE_VERSION, params=params)


def radio(
    interface_id: str,
    band: Band,
    *,
    tx_power_dbm: float,
    mac: str = "mac.tdma.v1",
    mac_params: Mapping[str, Any] | None = None,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
) -> RadioInterfaceSpec:
    """One ``Radio Interface`` of the kind the built-in places use."""
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=tx_power_dbm,
        antenna=model(antenna, **dict(antenna_params or {})),
        protocol_stack=model(mac, **dict(mac_params or {})),
    )


def base_station_radio(
    interface_id: str, band: Band, *, tx_power_dbm: float, **tdma: Any
) -> RadioInterfaceSpec:
    """The access Radio Interface of a base station: the cell's band, and the antenna above."""
    return radio(
        interface_id,
        band,
        tx_power_dbm=tx_power_dbm,
        antenna="ant.directional.v1",
        antenna_params=BASE_STATION_ANTENNA,
        mac_params=tdma or None,
    )


BASE_STATION_ACCESS_ANTENNA: tuple[str, Mapping[str, Any]] = (
    "ant.directional.v1",
    BASE_STATION_ANTENNA,
)
"""The antenna of a base station's access Radio Interface, as :func:`radio` takes it."""


def profile(
    profile_id: str,
    role: NodeRole,
    *interfaces: RadioInterfaceSpec,
    mobility: ModelSpecRef | None = None,
) -> NodeProfile:
    """A ``Node Profile`` of a node that stands still, unless ``mobility`` says how it moves."""
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=mobility if mobility is not None else model("mob.static.v1"),
        interfaces=interfaces,
    )


def standing_still() -> ModelSpecRef:
    return model("mob.static.v1")


def straight_line(velocity_mps: Position) -> ModelSpecRef:
    """``mob.linear.v1``: motion at one velocity, from wherever the node is placed."""
    return model("mob.linear.v1", velocity_mps=list(velocity_mps))


def loop_from(
    waypoints: Sequence[Position], distance_m: float
) -> tuple[Position, tuple[Position, ...]]:
    """A closed route begun ``distance_m`` metres along it: ``(where it begins, its corners from
    there)``.

    The corners are offsets in metres from the point the route begins at. The first of them is
    zero, the rest follow in the order they are reached, and the last stands one leg before the
    beginning again, so a closed route through them travels the whole loop and ends where it
    began. A point that begins exactly at a corner of the route sets out from that corner.
    """
    total = path_length(waypoints, closed=True)
    if total <= 0:
        raise ValueError("a route needs at least one leg of positive length")
    remaining = distance_m % total
    corners = [*waypoints, waypoints[0]]
    legs = [(start, end) for start, end in zip(corners, corners[1:], strict=False)]
    index = 0
    for number, (start, end) in enumerate(legs):
        length = math.dist(start, end)
        if length <= 0:
            continue
        index = number
        if remaining < length - 1e-9:
            break
        remaining -= length
        index = number + 1
    origin = along(waypoints, distance_m, closed=True)
    reached = [*corners[index + 1 :], *corners[1 : index + 1]]
    while reached and math.dist(reached[-1], origin) <= 1e-6:
        reached.pop()  # the corner the route begins at is not reached again: it is where it ends
    return origin, tuple(
        (snap(item[0] - origin[0], 6), snap(item[1] - origin[1], 6), snap(item[2] - origin[2], 6))
        for item in reached
    )


def waypoint_loop(corners: Sequence[Position], *, speed_mps: float) -> ModelSpecRef:
    """``mob.waypoints.v1`` over a closed loop: the ``corners`` are offsets in metres from the
    node's position, which is where the loop begins, and it is travelled at ``speed_mps``."""
    return model(
        "mob.waypoints.v1",
        waypoints_m=[list(corner) for corner in ((0.0, 0.0, 0.0), *corners)],
        speed_mps=float(speed_mps),
        closed_loop=True,
    )


def node(
    node_id: str,
    profile_id: str,
    position: Position,
    *subnet_ids: str,
    metadata: Mapping[str, str] | None = None,
) -> HeterogeneousNodeSpec:
    return HeterogeneousNodeSpec(
        node_id=node_id,
        profile_id=profile_id,
        subnet_ids=subnet_ids,
        position_m=position,
        metadata=dict(metadata or {}),
    )


def link(
    link_id: str,
    src_node_id: str,
    dst_node_id: str,
    *,
    src_interface: str = "rf0",
    dst_interface: str = "rf0",
    role: LinkRole = LinkRole.ACCESS,
) -> LogicalLinkSpec:
    return LogicalLinkSpec(
        link_id=link_id,
        src_node_id=src_node_id,
        src_interface_id=src_interface,
        dst_node_id=dst_node_id,
        dst_interface_id=dst_interface,
        link_role=role,
    )


def access_pair(terminal_id: str, station_id: str) -> tuple[LogicalLinkSpec, LogicalLinkSpec]:
    """The two ``Logical Link``s of one access: uplink and downlink.

    Each is named for both of its ends, so a terminal that may be served by several stations
    has a link of its own to each of them.
    """
    return (
        link(f"{terminal_id}-{station_id}-up", terminal_id, station_id),
        link(f"{station_id}-{terminal_id}-down", station_id, terminal_id),
    )


def flow(
    flow_id: str,
    src_node_id: str,
    dst_node_id: str,
    *,
    rate_pps: float,
    stop_s: float,
    start_s: float = 0.0,
    packet_size_bytes: int = 256,
    mcs: int = 2,
    poisson: bool = False,
) -> TrafficFlowSpec:
    """A flow of packets at ``rate_pps``: evenly spaced, or arriving as a Poisson process."""
    primitive = "traffic.poisson.v1" if poisson else "traffic.cbr.v1"
    return TrafficFlowSpec(
        flow_id=flow_id,
        src_node_id=src_node_id,
        dst_node_id=dst_node_id,
        model=model(primitive, rate_pps=rate_pps),
        start_s=start_s,
        stop_s=stop_s,
        packet_size_bytes=packet_size_bytes,
        mcs=mcs,
    )


def scenario(
    scenario_id: str,
    *,
    duration_s: float,
    path_loss_exponent: float,
    profiles: Iterable[NodeProfile],
    nodes: Iterable[HeterogeneousNodeSpec],
    links: Iterable[LogicalLinkSpec],
    flows: Iterable[TrafficFlowSpec],
    base_seed: int = 42,
    jammers: Mapping[str, JammerSpec] | None = None,
    faults: Mapping[str, FaultSpec] | None = None,
    max_interference_distance_m: float | None = None,
    plugin_bindings: Mapping[str, PluginBinding] | None = None,
    load_level: LoadLevel | None = None,
) -> ScenarioSpec:
    """A ``ScenarioSpec`` over log-distance propagation, keyed by the id of everything it holds.

    ``plugin_bindings`` are the ``Control Policy Plugin`` bindings the scene runs with, by instance
    id; a scene without any decides nothing while it runs. ``load_level`` states the ``Load Level``
    the traffic was built for, where the place offers more than one.
    """
    pruning = (
        InterferencePruningPolicy(max_distance_m=max_interference_distance_m)
        if max_interference_distance_m is not None
        else InterferencePruningPolicy()
    )
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=duration_s,
        environment=EnvironmentSpec(
            propagation=model("prop.log_distance.v1", exponent=path_loss_exponent)
        ),
        node_profiles={item.profile_id: item for item in profiles},
        nodes={item.node_id: item for item in nodes},
        logical_links={item.link_id: item for item in links},
        traffic_flows={item.flow_id: item for item in flows},
        jammers=dict(jammers or {}),
        faults=dict(faults or {}),
        interference_pruning=pruning,
        base_seed=base_seed,
        plugin_bindings=dict(plugin_bindings or {}),
        load_level=load_level,
    )


# -- the geometry of a place --------------------------------------------------------


def building(
    obstacle_id: str,
    name: str,
    x: float,
    y: float,
    size_x: float,
    size_y: float,
    height: float,
    *,
    material: str = "concrete",
    attenuation_db: float,
    base_m: float = 0.0,
    footprint_m: Sequence[tuple[float, float]] | None = None,
    rotation_deg: Position = (0.0, 0.0, 0.0),
    editable: bool = True,
    site_locked: bool = False,
) -> VenueObstacle:
    """A body that stands on the ground, or on ``base_m``, and rises ``height`` metres.

    A ``footprint_m`` makes it the polygon inside those corners; without one it is a box
    ``size_x`` by ``size_y`` centred on ``(x, y)``.
    """
    centre_z = snap(base_m + height / 2.0)
    if footprint_m is not None:
        return VenueObstacle(
            obstacle_id=obstacle_id,
            name=name,
            shape="polygon",
            position_m=(x, y, base_m),
            size_m=(1.0, 1.0, height),
            footprint_m=tuple(footprint_m),
            material=material,
            attenuation_db=attenuation_db,
            editable=editable,
            site_locked=site_locked,
        )
    return VenueObstacle(
        obstacle_id=obstacle_id,
        name=name,
        shape="box",
        position_m=(x, y, centre_z),
        size_m=(size_x, size_y, height),
        rotation_deg=rotation_deg,
        material=material,
        attenuation_db=attenuation_db,
        editable=editable,
        site_locked=site_locked,
    )


def column(
    obstacle_id: str,
    name: str,
    x: float,
    y: float,
    diameter: float,
    height: float,
    *,
    attenuation_db: float,
) -> VenueObstacle:
    """A cylinder standing on the ground: a pillar, a mast foundation, a mound of terrain."""
    return VenueObstacle(
        obstacle_id=obstacle_id,
        name=name,
        shape="cylinder",
        position_m=(x, y, snap(height / 2.0)),
        size_m=(diameter, diameter, height),
        attenuation_db=attenuation_db,
    )


def scenery(
    scenery_id: str,
    kind: SceneryKind,
    name: str = "",
    *,
    position: Position = (0.0, 0.0, 0.0),
    size: tuple[float, float, float] = (0.0, 0.0, 0.0),
    points: Sequence[tuple[float, float]] = (),
    attributes: Mapping[str, str] | None = None,
) -> VenueSceneryItem:
    """Something drawn in a venue that a radio wave ignores."""
    return VenueSceneryItem(
        scenery_id=scenery_id,
        kind=kind,
        name=name,
        position_m=position,
        size_m=size,
        points_m=tuple(points),
        attributes=dict(attributes or {}),
    )


def route(
    route_id: str,
    name: str,
    waypoints: Sequence[Position],
    *,
    closed_loop: bool = False,
    speed_mps: float = 1.0,
) -> VenueRoute:
    return VenueRoute(
        route_id=route_id,
        name=name,
        waypoints_m=tuple(waypoints),
        closed_loop=closed_loop,
        default_speed_mps=speed_mps,
    )


def ring(x_min: float, y_min: float, x_max: float, y_max: float, z: float) -> tuple[Position, ...]:
    """The four corners of a rectangle at height ``z``, clockwise from its south-west corner."""
    return (
        (x_min, y_min, z),
        (x_max, y_min, z),
        (x_max, y_max, z),
        (x_min, y_max, z),
    )


def along(waypoints: Sequence[Position], distance_m: float, *, closed: bool) -> Position:
    """The point ``distance_m`` metres along a path, from its first waypoint.

    A closed path starts again at its first waypoint once its end is reached.
    """
    total = path_length(waypoints, closed=closed)
    if closed and total > 0:
        distance_m %= total
    corners = [*waypoints, waypoints[0]] if closed else list(waypoints)
    remaining = distance_m
    for start, end in zip(corners, corners[1:], strict=False):
        length = math.dist(start, end)
        if length <= 0:
            continue
        if remaining <= length:
            share = remaining / length
            return (
                snap(start[0] + (end[0] - start[0]) * share),
                snap(start[1] + (end[1] - start[1]) * share),
                snap(start[2] + (end[2] - start[2]) * share),
            )
        remaining -= length
    return corners[-1]


def path_length(waypoints: Sequence[Position], *, closed: bool) -> float:
    corners = [*waypoints, waypoints[0]] if closed else list(waypoints)
    return sum(math.dist(start, end) for start, end in zip(corners, corners[1:], strict=False))


def nearest(subject: Position, candidates: Mapping[str, Position]) -> str:
    """The key of the candidate nearest to ``subject``, measured on the ground."""
    return min(
        candidates,
        key=lambda key: (math.dist(subject[:2], candidates[key][:2]), key),
    )


def reaches(start: Position, end: Position, target: Position, reach_m: float) -> bool:
    """Whether ``target`` comes within ``reach_m`` of the ground path from ``start`` to ``end``."""
    ax, ay = start[0], start[1]
    bx, by = end[0], end[1]
    px, py = target[0], target[1]
    dx, dy = bx - ax, by - ay
    squared = dx * dx + dy * dy
    share = 0.0 if squared == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / squared))
    return math.hypot(px - (ax + share * dx), py - (ay + share * dy)) <= reach_m
