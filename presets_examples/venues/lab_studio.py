"""实验室 — the laboratory: a real site of 17.85 m by 6.90 m with a ``Live Site`` in it.

The laboratory is the Digital Twin's place to calibrate. Two of its six transmitting branches
are the site's own RRUs, which are looked at and never changed; the partition they stand
beside is the site's own as well. Four more branches, two robot dogs and the rest of the
furniture are the twin's, and may be changed. What belongs to the site is written once, in
the venue's ``SiteBoundaryConfig``.

With the venue come fourteen precomputed fields:

* eleven ray fields — the reference signal a terminal would receive at every point of a grid
  over the floor, for one branch or for several, at one height or another, with the partition
  or without it;
* three walks, Test 1, Test 2 and Test 3, in the layout of measured walks: each a replay of
  the events a surveyor's probe would report along a path through the laboratory.

None of these are recordings, and none is the output of Sionna RT. They are reference
documents, computed here from the venue's own geometry by a plain model — a wave that loses
with distance, and loses more behind a body — and each says so in its ``source_note``. The
three walks are *synthetic reference data*: no measurement campaign has been connected yet, and
each walk says so three ways, for a reader to see before it calibrates anything by them — in
its ``name``, in its ``method``, which names what made it where a recorded walk's is empty
(:func:`wsim.twin.coverage.measurement_kind_of`), and in its ``source_note``. The laboratory
has therefore a calibration against reference data, and says so; it is not calibrated against
a measurement. A field traced by Sionna RT, or a walk from a measurement campaign, is imported
through the same seam (:func:`store_lab_fields`) and replaces the reference one.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from presets_examples.venues._common import (
    Band,
    Position,
    access_pair,
    along,
    building,
    column,
    flow,
    link,
    node,
    path_length,
    profile,
    radio,
    ring,
    route,
    scenario,
    scenery,
    snap,
)
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    ConfidenceLevel,
    CoverageFieldResponse,
    CoverageGridSpec,
    LinkRole,
    LogicalLinkSpec,
    NodeProfile,
    NodeRole,
    PrecomputedFieldRef,
    RealtimeEvent,
    RealtimeEventBatch,
    RealtimeEventType,
    RealtimeSourceKind,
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
    VenueSceneryItem,
    canonical_json_bytes,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.twin import PrecomputedFieldKind
from wsim.store import SqliteArtifactStore
from wsim.store.artifacts import OBJECTS_DIRNAME

VENUE_ID = "lab-studio"
VENUE_NAME = "实验室"
#: Version 1.1.0 marks its three walks as synthetic reference data, where 1.0.0 shipped them under
#: the name of measured walks. A venue is stored under a version for the content it was first
#: stored with, so a changed venue is shipped under a new version rather than under the old one,
#: and a store seeded before keeps the earlier one beside it.
VENUE_VERSION = "1.1.0"
SCENARIO_ID = VENUE_ID
#: The scene names its venue by version, so the scene of the laboratory whose walks are marked is
#: not the scene of the laboratory as it was first shipped: the store keeps the name of a scene
#: for the content it was first stored with, as it keeps a version of a venue, and a scene of the
#: park that changes is shipped under a name of its own, named for what is new in it. This one is
#: so named for its walks, and is stored beside ``lab-studio-patrol`` in a store seeded before its
#: walks were marked.
BUNDLE_ID = "lab-studio-patrol-marked-walks"
SEED = 7

#: Every built-in scene runs a minute, which is six hundred statistics windows of 100 ms.
DURATION_S = 60.0

BOUNDS_M: tuple[float, float, float, float, float, float] = (0.0, 17.85, 0.0, 6.9, 0.0, 3.2)

#: The laboratory's air interface at 2.4 GHz, and the band its branches are joined in.
ACCESS_BAND: Band = (2.4e9, 20e6)
FRONTHAUL_BAND: Band = (5.8e9, 40e6)
ACCESS_TDMA: Mapping[str, float] = {"frame_duration_s": 0.05, "slots_per_frame": 16}
FRONTHAUL_CSMA: Mapping[str, float] = {"contention_window_slots": 31}

#: Indoors a branch speaks quietly: 10 mW at the antenna, and a dog's handset a little less.
BRANCH_TX_POWER_DBM = 10.0
DOG_TX_POWER_DBM = 14.0

#: What the site's boundary says, in the words the laboratory's researchers use.
BOUNDARY_STATEMENT = "不修改现场设备"

#: The two branches that are the site's own, and are locked.
LIVE_BRANCHES: tuple[str, str] = ("rru-live-1", "rru-live-2")

#: Where each of the six transmitting branches is mounted, in metres from the corner by the
#: door. The two live ones are at either end of the north wall; the other four stand in the
#: two rooms the partition divides the laboratory into.
BRANCHES: Mapping[str, Position] = {
    "rru-live-1": (1.0, 6.0, 2.8),
    "rru-live-2": (16.8, 6.0, 2.8),
    "rru-3": (5.6, 0.6, 2.8),
    "rru-4": (12.3, 0.6, 2.8),
    "rru-5": (4.5, 6.3, 2.8),
    "rru-6": (13.4, 6.3, 2.8),
}

#: The branches joined in a ring, so that a command from any one of them reaches a dog served
#: by another, whatever stands between.
_FRONTHAUL_RING: tuple[str, ...] = ("rru-live-1", "rru-5", "rru-3", "rru-4", "rru-6", "rru-live-2")

#: The partition that is the site's own. It divides the laboratory into a west and an east
#: room and leaves a passage along its north wall, through which a dog or a surveyor walks.
PARTITION_ID = "partition"
_PARTITION_FOOTPRINT: tuple[tuple[float, float], ...] = (
    (8.85, 0.0),
    (9.05, 0.0),
    (9.05, 4.6),
    (8.85, 4.6),
)
_PARTITION_HEIGHT_M = 2.5

#: The loops the two robot dogs patrol when they follow their routes: one in each room, along
#: the aisles and clear of everything that stands in them.
_WEST_LOOP: tuple[Position, ...] = ring(3.0, 1.0, 8.3, 5.0, 0.0)
_EAST_LOOP: tuple[Position, ...] = ring(9.6, 1.0, 14.9, 5.0, 0.0)
DOG_ROUTES: Mapping[str, tuple[str, tuple[Position, ...]]] = {
    "dog-01": ("dog-01-patrol", _WEST_LOOP),
    "dog-02": ("dog-02-patrol", _EAST_LOOP),
}
_DOG_HEIGHT_M = 0.5

#: What names the three walks, in the words the owner chose for them (``Q36`` of
#: ``docs/design/redesign-deploy-ntn-grill.md``): they are synthetic reference data, made by a
#: program, and no measurement campaign stands behind them.
SYNTHETIC_REFERENCE_LABEL = "合成参考数据"
#: What a walk's ``method`` says made it. A walk a campaign recorded has no ``method``: nobody
#: computed it.
SYNTHETIC_REFERENCE_METHOD = "synthetic_reference"

#: The three walks: their id, where each one goes, the path walked, whether it closes on
#: itself, and how far along it the surveyor gets, in rounds of it or in metres of it.
_WALKS: tuple[tuple[str, str, tuple[Position, ...], bool, float], ...] = (
    ("walk-test-1", "西侧机房", _WEST_LOOP, True, 2.0),
    ("walk-test-2", "东侧机房", _EAST_LOOP, True, 2.0),
    (
        "walk-test-3",
        "穿过隔断通道",
        ((2.0, 5.05, 0.0), (16.0, 5.05, 0.0), (2.0, 5.05, 0.0)),
        False,
        1.0,
    ),
)


def _walk_name(index: int, where: str) -> str:
    """What a walk is called, as the venue lists it and the console shows it."""
    return f"{SYNTHETIC_REFERENCE_LABEL} Test {index}：{where}"


#: How the surveyor walks, how often the probe reports, and when the walk began. The moment is
#: a fixed one, as the collector's clock wrote it: never the present.
_PROBE_ID = "probe-01"
_PROBE_SPEED_MPS = 0.8
_PROBE_HEIGHT_M = 1.5
_SECONDS_BETWEEN_READINGS = 1.0
_WALK_EPOCH = datetime(2026, 11, 3, 9, 0, 0)

#: How far a reading lies below the reference field on average, in dB. A model and a real
#: room never agree exactly; this is what calibrating a field against a walk finds.
_MEASUREMENT_BIAS_DB = -3.2

#: The ground the ray fields are given over, in steps of a quarter metre.
FIELD_BOUNDS_M: tuple[float, float, float, float] = (0.0, 17.85, 0.0, 6.9)
FIELD_STEP_M = 0.25

#: The model behind the reference fields: free space at one metre, then a wave that loses
#: faster indoors, and loses again behind a body.
INDOOR_PATH_LOSS_EXPONENT = 3.0

#: The object-store category that holds a venue's precomputed fields, and their file suffix.
FIELD_CATEGORY = "twin_fields"
FIELD_SUFFIX = ".json"

_REFERENCE_FIELD_NOTE = (
    "A reference field computed from the venue's own geometry by the model in"
    " presets_examples/venues/lab_studio.py, not a field traced by Sionna RT: it stands in"
    " until one traced by Sionna RT is imported."
)


# -- what stands in the laboratory -----------------------------------------------


def _partition() -> VenueObstacle:
    """The site's partition: rises from the floor along its footprint and is never edited."""
    return building(
        PARTITION_ID,
        "现场隔断",
        8.95,
        2.3,
        1.0,
        1.0,
        _PARTITION_HEIGHT_M,
        material="concrete",
        attenuation_db=18.0,
        footprint_m=_PARTITION_FOOTPRINT,
        editable=False,
        site_locked=True,
    )


def lab_obstacles() -> tuple[VenueObstacle, ...]:
    """What stands in the laboratory: the site's partition, then the twin's own furniture."""
    furniture = (
        building(
            "rack-row-west",
            "西侧机柜",
            3.0,
            5.9,
            4.0,
            0.8,
            2.0,
            material="metal",
            attenuation_db=12.0,
        ),
        building(
            "rack-row-east",
            "东侧机柜",
            14.6,
            5.9,
            4.0,
            0.8,
            2.0,
            material="metal",
            attenuation_db=12.0,
        ),
        building(
            "bench-west", "西侧工作台", 5.0, 2.4, 3.6, 1.0, 0.9, material="wood", attenuation_db=4.0
        ),
        building(
            "bench-east",
            "东侧工作台",
            12.9,
            2.4,
            3.6,
            1.0,
            0.9,
            material="wood",
            attenuation_db=4.0,
        ),
        building(
            "shield-cage", "屏蔽笼", 1.6, 1.2, 2.2, 1.8, 2.4, material="metal", attenuation_db=25.0
        ),
        column("pillar-1", "立柱 1", 6.0, 3.45, 0.5, 3.2, attenuation_db=12.0),
        column("pillar-2", "立柱 2", 11.8, 3.45, 0.5, 3.2, attenuation_db=12.0),
        building(
            "tool-cabinet",
            "工具柜",
            16.4,
            1.0,
            1.6,
            0.9,
            1.8,
            material="metal",
            attenuation_db=10.0,
        ),
    )
    return (_partition(), *furniture)


#: The laboratory's bodies, built once: every field and every walk is computed against them.
_BODIES: tuple[VenueObstacle, ...] = lab_obstacles()


def live_site_default_state() -> dict[str, Any]:
    """The state the ``Live Site`` is restored to: its two base stations as the site left them.

    The digest of this document is the venue's ``factory_default_snapshot_sha256``. It names
    nothing the twin may change: only what the site owns, and where it stands.
    """
    return {
        "venue_id": VENUE_ID,
        "venue_version": VENUE_VERSION,
        "boundary_statement": BOUNDARY_STATEMENT,
        "base_stations": {
            branch_id: {
                "position_m": list(BRANCHES[branch_id]),
                "online": True,
                "tx_power_dbm": BRANCH_TX_POWER_DBM,
                "band_center_hz": ACCESS_BAND[0],
                "bandwidth_hz": ACCESS_BAND[1],
            }
            for branch_id in LIVE_BRANCHES
        },
        "obstacles": {PARTITION_ID: "现场隔断"},
    }


def live_site_boundary() -> SiteBoundaryConfig:
    """What of the laboratory is the site's own: its two base stations, the partition, and
    the state both are restored to."""
    return SiteBoundaryConfig(
        has_live_site=True,
        locked_node_ids=LIVE_BRANCHES,
        locked_obstacle_ids=(PARTITION_ID,),
        boundary_statement=BOUNDARY_STATEMENT,
        factory_default_snapshot_sha256=sha256_canonical(live_site_default_state()),
    )


def _floor_line(path: Sequence[Position]) -> tuple[tuple[float, float], ...]:
    return tuple((x, y) for x, y, _ in path)


def _scenery() -> tuple[VenueSceneryItem, ...]:
    """What is drawn in the laboratory and ignores a wave: the three walks, the passage through
    the partition, and the name of each room."""
    walks = tuple(
        scenery(
            field_id,
            "road",
            _walk_name(index, where),
            points=_floor_line(path),
            attributes={"colour": "#4477aa", "width_m": "0.2"},
        )
        for index, (field_id, where, path, _, _) in enumerate(_WALKS, start=1)
    )
    passage = scenery(
        "passage",
        "road",
        "隔断通道",
        points=((2.0, 5.05), (16.0, 5.05)),
        attributes={"width_m": "0.9"},
    )
    rooms = (
        scenery("label-west-room", "label", "西侧机房", position=(4.5, 0.2, 0.0)),
        scenery("label-east-room", "label", "东侧机房", position=(13.5, 0.2, 0.0)),
    )
    return (*walks, passage, *rooms)


def build_lab_venue() -> TwinVenue:
    """The laboratory: its bounds, what stands in it, the boundary of its ``Live Site``, and
    the fourteen precomputed fields that come with it."""
    patrols = tuple(
        route(route_id, f"{dog_id} 的巡检路线", corners, closed_loop=True, speed_mps=1.0)
        for dog_id, (route_id, corners) in DOG_ROUTES.items()
    )
    walks = tuple(
        route(
            field_id,
            _walk_name(index, where),
            path,
            closed_loop=closed,
            speed_mps=_PROBE_SPEED_MPS,
        )
        for index, (field_id, where, path, closed, _) in enumerate(_WALKS, start=1)
    )
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.INDOOR_LAB,
        seed=SEED,
        description="A laboratory of 17.85 m by 6.90 m with two live RRUs the site never lets"
        " be changed, four more branches, and two robot dogs.",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="The corner by the door is (0, 0); x runs along the 17.85 m wall."
        ),
        obstacles=lab_obstacles(),
        scenery=_scenery(),
        routes=(*patrols, *walks),
        site_boundary=live_site_boundary(),
        precomputed_fields=tuple(ref for ref, _ in _field_payloads()),
    )


# -- the network ----------------------------------------------------------------


def lab_profiles() -> dict[str, NodeProfile]:
    """A branch, which serves terminals on one Radio Interface and its peers on another, and a
    robot dog."""
    return {
        "lab-branch": profile(
            "lab-branch",
            NodeRole.GATEWAY,
            radio("rf0", ACCESS_BAND, tx_power_dbm=BRANCH_TX_POWER_DBM, mac_params=ACCESS_TDMA),
            radio(
                "rf1",
                FRONTHAUL_BAND,
                tx_power_dbm=BRANCH_TX_POWER_DBM,
                mac="mac.csma.v1",
                mac_params=FRONTHAUL_CSMA,
            ),
        ),
        "lab-robot-dog": profile(
            "lab-robot-dog",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=DOG_TX_POWER_DBM, mac_params=ACCESS_TDMA),
        ),
    }


def build_lab_scenario() -> ScenarioSpec:
    """The laboratory's network: six branches joined in a ring, and two dogs each of which any
    branch may serve."""
    branches = tuple(
        node(
            branch_id,
            "lab-branch",
            position,
            "lab-air",
            "lab-fronthaul",
            metadata={
                "terminal_type": "base_station",
                "live_site": "true" if branch_id in LIVE_BRANCHES else "false",
            },
        )
        for branch_id, position in BRANCHES.items()
    )
    dogs = tuple(
        node(
            dog_id,
            "lab-robot-dog",
            (corners[0][0], corners[0][1], _DOG_HEIGHT_M),
            "lab-air",
            metadata={"terminal_type": "robot_dog", "route_id": route_id, "speed_mps": "1.0"},
        )
        for dog_id, (route_id, corners) in DOG_ROUTES.items()
    )
    links: list[LogicalLinkSpec] = []
    for dog_id in DOG_ROUTES:
        for branch_id in BRANCHES:
            links += access_pair(dog_id, branch_id)
    ring_of_branches = (*_FRONTHAUL_RING[1:], _FRONTHAUL_RING[0])
    for here, there in zip(_FRONTHAUL_RING, ring_of_branches, strict=True):
        links.append(
            link(
                f"{here}-{there}-fronthaul",
                here,
                there,
                src_interface="rf1",
                dst_interface="rf1",
                role=LinkRole.BACKBONE,
            )
        )
    flows: tuple[TrafficFlowSpec, ...] = (
        flow(
            "dog-01-video-1",
            "dog-01",
            "rru-live-1",
            rate_pps=8.0,
            stop_s=DURATION_S,
            packet_size_bytes=512,
        ),
        flow(
            "dog-01-video-2",
            "dog-01",
            "rru-live-1",
            rate_pps=8.0,
            stop_s=DURATION_S,
            packet_size_bytes=512,
        ),
        flow("dog-01-telemetry", "dog-01", "rru-live-1", rate_pps=2.0, stop_s=DURATION_S),
        flow("dog-02-telemetry", "dog-02", "rru-live-2", rate_pps=2.0, stop_s=DURATION_S),
        flow("rru-3-command", "rru-3", "dog-01", rate_pps=5.0, stop_s=DURATION_S),
        flow("rru-4-command", "rru-4", "dog-02", rate_pps=5.0, stop_s=DURATION_S),
    )
    return scenario(
        SCENARIO_ID,
        duration_s=DURATION_S,
        path_loss_exponent=INDOOR_PATH_LOSS_EXPONENT,
        profiles=lab_profiles().values(),
        nodes=(*branches, *dogs),
        links=links,
        flows=flows,
        base_seed=SEED,
    )


def build_lab_bundle(venue: TwinVenue | None = None) -> TwinSceneBundle:
    """The laboratory as an experiment: a dog's patrol, a virtual branch switched off and on,
    interference let into the east room, and a reading taken — none of it touching the site."""
    venue = venue if venue is not None else build_lab_venue()
    return TwinSceneBundle(
        bundle_id=BUNDLE_ID,
        name="实验室：机器狗巡检",
        description="A robot dog patrols the west room while a virtual branch is switched off"
        " and on and interference is let into the east room. The two live RRUs are only"
        " ever read.",
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=build_lab_scenario(),
        timeline_actions=(
            TimelineAction(
                action_id="move-1",
                kind="move",
                at_s=5.0,
                target_id="dog-01",
                params={"route_id": "dog-01-patrol"},
            ),
            TimelineAction(
                action_id="off-1",
                kind="station_switch",
                at_s=20.0,
                target_id="rru-5",
                params={"on": False},
            ),
            TimelineAction(
                action_id="jam-1",
                kind="interference",
                at_s=30.0,
                target_id="dog-02",
                params={"tx_power_dbm": 30.0, "bandwidth_hz": 20e6},
            ),
            TimelineAction(
                action_id="on-1",
                kind="station_switch",
                at_s=40.0,
                target_id="rru-5",
                params={"on": True},
            ),
            TimelineAction(
                action_id="sample-1",
                kind="sample",
                at_s=45.0,
                target_id="dog-01",
                params={"metric": "sinr_db"},
            ),
        ),
        binding_map=BindingMap(
            raw_to_node_id={"DOG-01": "dog-01", "DOG-02": "dog-02"},
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-03T09:00:00.000Z",
        ),
    )


# -- the reference model behind the fields ---------------------------------------


def _free_space_loss_db(frequency_hz: float) -> float:
    """What a wave loses over one metre in free space, at ``frequency_hz``."""
    return 20.0 * math.log10(frequency_hz) - 147.55


def _ground_rectangle(obstacle: VenueObstacle) -> tuple[float, float, float, float]:
    """The rectangle a body covers on the floor: the smallest box around it, whatever its shape."""
    if obstacle.footprint_m is not None:
        xs = [point[0] for point in obstacle.footprint_m]
        ys = [point[1] for point in obstacle.footprint_m]
        return min(xs), min(ys), max(xs), max(ys)
    half_x, half_y = obstacle.size_m[0] / 2.0, obstacle.size_m[1] / 2.0
    x, y, _ = obstacle.position_m
    return x - half_x, y - half_y, x + half_x, y + half_y


def _top_of(obstacle: VenueObstacle) -> float:
    """How high a body reaches: a polygon rises from where it is placed, a box is centred."""
    base = (
        obstacle.position_m[2]
        if obstacle.footprint_m is not None
        else obstacle.position_m[2] - obstacle.size_m[2] / 2.0
    )
    return base + obstacle.size_m[2]


def _blocks_box(
    start: Position,
    end: Position,
    top: float,
    min_x: float,
    min_y: float,
    max_x: float,
    max_y: float,
) -> bool:
    """Whether the straight path from ``start`` to ``end`` passes through an obstacle box."""
    if (start[2] if start[2] < end[2] else end[2]) >= top:
        return False
    sx, sy = start[0], start[1]
    dx, dy = end[0] - sx, end[1] - sy
    enter, leave = 0.0, 1.0
    if dx == 0.0:
        if sx < min_x or sx > max_x:
            return False
    elif dx > 0.0:
        w = (min_x - sx) / dx
        if w > enter:
            enter = w
        w = (max_x - sx) / dx
        if w < leave:
            leave = w
    else:
        w = (max_x - sx) / dx
        if w > enter:
            enter = w
        w = (min_x - sx) / dx
        if w < leave:
            leave = w
    if enter > leave:
        return False
    if dy == 0.0:
        return min_y <= sy <= max_y
    if dy > 0.0:
        w = (min_y - sy) / dy
        if w > enter:
            enter = w
        w = (max_y - sy) / dy
        if w < leave:
            leave = w
    else:
        w = (max_y - sy) / dy
        if w > enter:
            enter = w
        w = (min_y - sy) / dy
        if w < leave:
            leave = w
    return enter <= leave


_BODY_BOXES: tuple[tuple[str, float, float, float, float, float, float], ...] = tuple(
    (obstacle.obstacle_id, obstacle.attenuation_db, _top_of(obstacle), *_ground_rectangle(obstacle))
    for obstacle in _BODIES
)


def _blocks(start: Position, end: Position, obstacle: VenueObstacle) -> bool:
    """Whether the straight path from ``start`` to ``end`` passes through ``obstacle``."""
    return _blocks_box(start, end, _top_of(obstacle), *_ground_rectangle(obstacle))


def _reference_signal_dbm(
    point: Position, branch_id: str, *, frequency_hz: float, without: Sequence[str] = ()
) -> float:
    """The reference signal a terminal at ``point`` would receive from one branch, in dBm.

    A plain model of the place, and not a ray trace: the wave leaves the branch, loses faster
    indoors than it would in free space, and loses again behind every body between the two. A
    small ripple stands in for the standing waves a real room has.
    """
    branch_pos = BRANCHES[branch_id]
    distance_m = max(math.dist(branch_pos, point), 1.0)
    loss_db = _free_space_loss_db(frequency_hz) + INDOOR_PATH_LOSS_EXPONENT * 10.0 * math.log10(
        distance_m
    )
    if without:
        for obstacle_id, attenuation_db, top, min_x, min_y, max_x, max_y in _BODY_BOXES:
            if obstacle_id not in without and _blocks_box(
                branch_pos, point, top, min_x, min_y, max_x, max_y
            ):
                loss_db += attenuation_db
    else:
        for _, attenuation_db, top, min_x, min_y, max_x, max_y in _BODY_BOXES:
            if _blocks_box(branch_pos, point, top, min_x, min_y, max_x, max_y):
                loss_db += attenuation_db
    x, y, _ = point
    ripple_db = 1.2 * math.sin(2.1 * x + 0.7 * y) * math.cos(1.3 * y)
    return snap(BRANCH_TX_POWER_DBM - loss_db + ripple_db, 2)


def _strongest_signal_dbm(
    point: Position, branch_ids: Sequence[str], *, frequency_hz: float, without: Sequence[str] = ()
) -> tuple[float, str]:
    """The best reference signal at ``point`` from the branches named, in dBm, and its branch."""
    return max(
        (
            _reference_signal_dbm(point, branch_id, frequency_hz=frequency_hz, without=without),
            branch_id,
        )
        for branch_id in branch_ids
    )


def _field_axis(low: float, high: float) -> tuple[float, ...]:
    """The coordinates of one axis of the grid: from ``low`` in steps, up to ``high``."""
    return tuple(
        low + step * FIELD_STEP_M for step in range(math.ceil((high - low) / FIELD_STEP_M))
    )


_FIELD_XS = _field_axis(FIELD_BOUNDS_M[0], FIELD_BOUNDS_M[1])
_FIELD_YS = _field_axis(FIELD_BOUNDS_M[2], FIELD_BOUNDS_M[3])

#: The eleven ray fields: which branches, at which frequency, at which height, and which bodies
#: left out. One for each branch, then five the twin asks of the place as a whole: the
#: strongest signal at the height a probe is carried and at the height a dog walks, that of
#: the site's own branches alone, that at another band, and that without the partition.
_RAY_FIELDS: tuple[tuple[str, str, tuple[str, ...], float, float, tuple[str, ...]], ...] = (
    *(
        (
            f"rt-{branch_id}-2g4",
            f"{name} 的参考信号场（2.4 GHz）",
            (branch_id,),
            ACCESS_BAND[0],
            _PROBE_HEIGHT_M,
            (),
        )
        for branch_id, name in (
            ("rru-live-1", "现场 RRU 1"),
            ("rru-live-2", "现场 RRU 2"),
            ("rru-3", "分支 3"),
            ("rru-4", "分支 4"),
            ("rru-5", "分支 5"),
            ("rru-6", "分支 6"),
        )
    ),
    (
        "rt-all-2g4",
        "全分支最强参考信号场（2.4 GHz）",
        tuple(BRANCHES),
        ACCESS_BAND[0],
        _PROBE_HEIGHT_M,
        (),
    ),
    (
        "rt-all-2g4-h0p5",
        "全分支最强参考信号场（2.4 GHz，机器狗高度）",
        tuple(BRANCHES),
        ACCESS_BAND[0],
        _DOG_HEIGHT_M,
        (),
    ),
    (
        "rt-live-2g4",
        "现场两台 RRU 的最强参考信号场（2.4 GHz）",
        LIVE_BRANCHES,
        ACCESS_BAND[0],
        _PROBE_HEIGHT_M,
        (),
    ),
    ("rt-all-5g8", "全分支最强参考信号场（5.8 GHz）", tuple(BRANCHES), 5.8e9, _PROBE_HEIGHT_M, ()),
    (
        "rt-all-2g4-no-partition",
        "反事实：移走隔断后的全分支最强参考信号场（2.4 GHz）",
        tuple(BRANCHES),
        ACCESS_BAND[0],
        _PROBE_HEIGHT_M,
        (PARTITION_ID,),
    ),
)


# -- the fields -----------------------------------------------------------------


@dataclass(frozen=True)
class LabField:
    """One precomputed field of the laboratory: its reference in the venue, and the document
    that reference points to.

    ``payload`` is the document as the store keeps it, in canonical JSON, and the digest of
    those bytes is ``ref.artifact_sha256``.
    """

    ref: PrecomputedFieldRef
    document: CoverageFieldResponse | RealtimeEventBatch

    @property
    def payload(self) -> bytes:
        return canonical_json_bytes(self.document)


def lab_field_uri(payload: bytes) -> str:
    """The store-relative address a field's bytes have, from the bytes alone."""
    digest = sha256_bytes(payload)
    return f"{OBJECTS_DIRNAME}/{FIELD_CATEGORY}/{digest[:2]}/{digest}{FIELD_SUFFIX}"


def _field_ref(
    field_id: str,
    name: str,
    document: CoverageFieldResponse | RealtimeEventBatch,
    *,
    kind: PrecomputedFieldKind,
    method: str,
    frequency_hz: float,
    source_note: str,
) -> PrecomputedFieldRef:
    payload = canonical_json_bytes(document)
    return PrecomputedFieldRef(
        field_id=field_id,
        name=name,
        kind=kind,
        method=method,
        center_freq_hz=frequency_hz,
        uri=lab_field_uri(payload),
        artifact_sha256=sha256_bytes(payload),
        source_note=source_note,
    )


def build_lab_ray_fields() -> tuple[LabField, ...]:
    """The laboratory's eleven ray fields, as documents and the references that point to them."""
    fields: list[LabField] = []
    for field_id, name, branch_ids, frequency_hz, height_m, without in _RAY_FIELDS:
        values = tuple(
            tuple(
                _strongest_signal_dbm(
                    (x, y, height_m), branch_ids, frequency_hz=frequency_hz, without=without
                )[0]
                for x in _FIELD_XS
            )
            for y in _FIELD_YS
        )
        document = CoverageFieldResponse(
            field_id=field_id,
            venue_id=VENUE_ID,
            venue_version=VENUE_VERSION,
            grid=CoverageGridSpec(bounds_m=FIELD_BOUNDS_M, step_m=FIELD_STEP_M, height_m=height_m),
            source="builtin_ray_caster",
            values=values,
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
        )
        fields.append(
            LabField(
                _field_ref(
                    field_id,
                    name,
                    document,
                    kind="ray_field",
                    method="builtin_ray_caster",
                    frequency_hz=frequency_hz,
                    source_note=_REFERENCE_FIELD_NOTE,
                ),
                document,
            )
        )
    return tuple(fields)


def build_lab_measured_walks() -> tuple[LabField, ...]:
    """The laboratory's three walks, as replays of what a surveyor's probe would report.

    They are synthetic reference data and are marked so: ``method`` names what made them, which
    is what tells a calibration that it is not standing on a measurement.
    """
    step_m = _PROBE_SPEED_MPS * _SECONDS_BETWEEN_READINGS
    fields: list[LabField] = []
    for number, (field_id, where, path, closed, extent) in enumerate(_WALKS, start=1):
        name = _walk_name(number, where)
        distance_m = path_length(path, closed=closed) * extent
        events: list[RealtimeEvent] = []
        for index in range(int(distance_m / step_m) + 1):
            point = along(path, index * step_m, closed=closed)
            probe_at = (point[0], point[1], _PROBE_HEIGHT_M)
            model_dbm, serving = _strongest_signal_dbm(
                probe_at, tuple(BRANCHES), frequency_hz=ACCESS_BAND[0]
            )
            neighbours = [
                {
                    "cell_id": branch_id,
                    "rsrp_dbm": _reference_signal_dbm(
                        probe_at, branch_id, frequency_hz=ACCESS_BAND[0]
                    ),
                }
                for branch_id in BRANCHES
            ]
            stamp = (
                _WALK_EPOCH + timedelta(seconds=index * _SECONDS_BETWEEN_READINGS)
            ).isoformat() + "Z"
            events += [
                RealtimeEvent(
                    event_id=f"evt-{2 * index:06d}",
                    seq=2 * index,
                    timestamp_utc=stamp,
                    object_id=_PROBE_ID,
                    event_type=RealtimeEventType.KINEMATICS,
                    payload={
                        "position_m": [point[0], point[1], _PROBE_HEIGHT_M],
                        "speed_mps": _PROBE_SPEED_MPS,
                    },
                ),
                RealtimeEvent(
                    event_id=f"evt-{2 * index + 1:06d}",
                    seq=2 * index + 1,
                    timestamp_utc=stamp,
                    object_id=_PROBE_ID,
                    event_type=RealtimeEventType.RF_MEASUREMENT,
                    payload={
                        "rsrp_dbm": snap(
                            model_dbm
                            + _MEASUREMENT_BIAS_DB
                            + 0.9 * math.sin(0.41 * index)
                            + 0.4 * math.cos(1.7 * index),
                            2,
                        ),
                        "serving_cell_id": serving,
                        "neighbors": neighbours,
                    },
                ),
            ]
        document = RealtimeEventBatch(
            stream_id=f"lab-{field_id}",
            source_kind=RealtimeSourceKind.REPLAY,
            events=tuple(events),
        )
        fields.append(
            LabField(
                _field_ref(
                    field_id,
                    name,
                    document,
                    kind="measured_walk",
                    method=SYNTHETIC_REFERENCE_METHOD,
                    frequency_hz=ACCESS_BAND[0],
                    source_note=(
                        f"Synthetic reference data ({SYNTHETIC_REFERENCE_LABEL}): a trace in the"
                        f" layout of a measured walk through the laboratory's {where}, computed"
                        " by presets_examples/venues/lab_studio.py from the venue's own geometry."
                        " It is not a recording, and no measurement stands behind it. Replace it"
                        " with the campaign's export."
                    ),
                ),
                document,
            )
        )
    return tuple(fields)


def build_lab_fields() -> tuple[LabField, ...]:
    """Every field the laboratory ships: eleven ray fields, then three walks of reference data."""
    return (*build_lab_ray_fields(), *build_lab_measured_walks())


@functools.cache
def _field_payloads() -> tuple[tuple[PrecomputedFieldRef, bytes], ...]:
    """The reference and the bytes of every field the laboratory ships, computed once.

    Both are immutable — a frozen record and a sequence of bytes — and both come of a
    computation that reads nothing but the laboratory's own geometry. Keeping them is
    therefore the same as computing them again, and only faster: the venue names the fields,
    the seeding writes them, and neither should compute them for itself.
    """
    return tuple((field.ref, field.payload) for field in build_lab_fields())


def store_lab_fields(store: SqliteArtifactStore) -> tuple[PrecomputedFieldRef, ...]:
    """Put the laboratory's fourteen precomputed fields into ``store``; return their references.

    Each document is written once, under the digest of its bytes, as every object of the
    store is, so writing a field again changes nothing. The references returned are those the
    venue carries: after this call the store holds what the venue names. A field traced by
    Sionna RT, or a walk recorded in a campaign, is brought in the same way, as bytes and a
    digest.
    """
    refs: list[PrecomputedFieldRef] = []
    for ref, payload in _field_payloads():
        uri, digest = store.put_bytes(FIELD_CATEGORY, payload, FIELD_SUFFIX)
        if (uri, digest) != (ref.uri, ref.artifact_sha256):
            raise ArtifactIntegrityError(
                f"the field {ref.field_id!r} is stored at {uri!r} with sha256 {digest}, but"
                f" the venue names it at {ref.uri!r} with sha256 {ref.artifact_sha256}",
                details={
                    "field_id": ref.field_id,
                    "uri": uri,
                    "sha256": digest,
                    "reason": "field_address_mismatch",
                },
            )
        refs.append(ref)
    return tuple(refs)
