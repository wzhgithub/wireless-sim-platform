"""Frozen contracts of the Digital Twin and of the High-Speed Heterogeneous Network simulation.

A ``TwinVenue`` describes a place — its bounds, what stands in it, and what of it belongs to a
``Live Site`` and may never be changed. It is versioned on its own and never widens a
``ScenarioSpec``: a venue says where, a scenario says what communicates. A ``TwinSceneBundle`` is
the two together with the site's boundary, a script of timed actions and the ``Binding Map``, and
is what a twin session holds and the scene library saves.

Around them are what the twin services exchange with the console: the playback of a run window by
window, coverage fields and the deltas between them, the analyses asked of a scene, the results of
the algorithms benchmarked against one another, the vocabulary the console labels things with, a
live edit and the recomputation it asks for, and the state of the job pipeline and of the engine
backends.

Every model is frozen and refuses a field it does not declare. A rule that needs more than one
field is a validator on its model, so that it holds wherever the model is read — from a request,
from the store, or from an imported file — and not only where a caller remembers to check.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from wsim.contracts.enums import (
    ConfidenceLevel,
    EngineBackendKind,
    JobStatus,
    NodeRole,
    VenueKind,
)
from wsim.contracts.models import (
    BindingMap,
    FrozenModel,
    PacketEventRecord,
    ScenarioSpec,
    SimulationMetricsSummary,
)

#: A SHA-256 digest as the platform writes it: 64 lowercase hexadecimal characters.
Sha256Hex = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]

#: A share or a utilisation: from nothing (0) to all of it (1).
Ratio = Annotated[float, Field(ge=0.0, le=1.0)]

ObstacleShape = Literal["box", "polygon", "cylinder"]
SceneryKind = Literal["road", "river", "green", "tree", "label"]
PrecomputedFieldKind = Literal["ray_field", "measured_walk"]
TimelineActionKind = Literal["move", "station_switch", "interference", "sample"]
LinkDirection = Literal["uplink", "downlink"]
PlaybackEventKind = Literal["handover", "occlusion", "interference", "fault", "control_decision"]
CoverageMethod = Literal["builtin_ray_caster", "sionna_rt"]
CoverageFieldSource = Literal["builtin_ray_caster", "sionna_rt", "measured", "measured_calibrated"]
CorrelationFactorKind = Literal[
    "occlusion", "handover", "interference", "congestion", "fault", "control_decision"
]
AlgorithmValueOrigin = Literal["measured", "modelled", "archived"]
AlgorithmStepStatus = Literal["succeeded", "failed", "skipped"]
LiveEditTarget = Literal["node", "radio_interface", "obstacle", "route", "traffic_flow", "jammer"]
LiveEditOp = Literal["set", "add", "remove"]
JobStageName = Literal[
    "gateway_ingest",
    "compile_validate",
    "materialize",
    "engine_run",
    "analyze_verify",
    "archive",
]
JobStageStatus = Literal["started", "succeeded", "failed"]

# ---------------------------------------------------------------------------
# 1. The venue: what stands in a place
# ---------------------------------------------------------------------------


def _duplicated(names: Iterable[str]) -> list[str]:
    """The names that were given to more than one thing, in alphabetical order."""
    counts = Counter(names)
    return sorted(name for name, count in counts.items() if count > 1)


def _has_extent(low: float, high: float) -> bool:
    """Whether a span from ``low`` to ``high`` covers something: both ends are finite numbers,
    and the lower one is below the upper one."""
    return math.isfinite(low) and math.isfinite(high) and low < high


def _is_a_table(values: tuple[tuple[float, ...], ...]) -> bool:
    """Whether ``values`` holds at least one value and every row has the first row's length."""
    return bool(values) and bool(values[0]) and all(len(row) == len(values[0]) for row in values)


class VenueTransform(FrozenModel):
    """Where an imported model stands in a venue: metres from the origin, degrees about each
    axis, and a factor to draw it by."""

    position_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: PositiveFloat = 1.0


class VenueObstacle(FrozenModel):
    """A body in a venue that a radio wave may have to pass through: a building, a partition, a
    machine.

    ``position_m`` is the centre of the body. ``size_m`` is its extent on the three axes — for a
    cylinder its diameter twice and its height — and every one of the three is greater than zero.
    A ``polygon`` gives the corners of its footprint in ``footprint_m``; the other shapes have
    none.
    """

    obstacle_id: str = Field(min_length=1)
    name: str = ""
    shape: ObstacleShape = "box"
    position_m: tuple[float, float, float]
    size_m: tuple[PositiveFloat, PositiveFloat, PositiveFloat]
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    footprint_m: tuple[tuple[float, float], ...] | None = None
    material: str = "concrete"
    attenuation_db: NonNegativeFloat = 0.0
    editable: bool = True
    site_locked: bool = False

    @model_validator(mode="after")
    def _its_shape_and_its_footprint_agree(self) -> Self:
        if self.shape == "polygon":
            if self.footprint_m is None or len(self.footprint_m) < 3:
                raise ValueError(
                    "a polygon obstacle gives the corners of its footprint in footprint_m,"
                    " at least three of them"
                )
        elif self.footprint_m is not None:
            raise ValueError(f"a {self.shape!r} obstacle has no footprint_m")
        if self.site_locked and self.editable:
            raise ValueError("a site_locked obstacle belongs to a Live Site and is not editable")
        return self


class VenueSceneryItem(FrozenModel):
    """Something drawn in a venue that a radio wave ignores: a road, a river, a lawn, a tree, a
    caption."""

    scenery_id: str = Field(min_length=1)
    kind: SceneryKind
    name: str = ""
    position_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    size_m: tuple[NonNegativeFloat, NonNegativeFloat, NonNegativeFloat] = (0.0, 0.0, 0.0)
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    points_m: tuple[tuple[float, float], ...] = ()
    attributes: dict[str, str] = Field(default_factory=dict)


class GltfAssetRef(FrozenModel):
    """An imported glTF or GLB model that gives a venue part of its appearance. It is stored by
    the digest of its content, like every artifact."""

    asset_sha256: Sha256Hex
    uri: str = Field(min_length=1)
    transform: VenueTransform = Field(default_factory=VenueTransform)


class VenueRoute(FrozenModel):
    """A named path in a venue that a node can be told to follow, through its waypoints."""

    route_id: str = Field(min_length=1)
    name: str = ""
    waypoints_m: tuple[tuple[float, float, float], ...] = Field(min_length=2)
    closed_loop: bool = False
    default_speed_mps: PositiveFloat = 1.0


class SiteBoundaryConfig(FrozenModel):
    """What of a scene belongs to a ``Live Site``: the nodes and obstacles that are looked at and
    never changed, the statement of that boundary, and the snapshot to restore the site from."""

    has_live_site: bool = False
    locked_node_ids: tuple[str, ...] = ()
    locked_obstacle_ids: tuple[str, ...] = ()
    boundary_statement: str = ""
    factory_default_snapshot_sha256: Sha256Hex | None = None


class PrecomputedFieldRef(FrozenModel):
    """A field computed before a run and stored with a venue: a ray-traced field, or the record of
    a measured walk."""

    field_id: str = Field(min_length=1)
    name: str = ""
    kind: PrecomputedFieldKind = "ray_field"
    method: str = ""
    """Who computed a ray field, such as ``sionna_rt``; empty for a measured walk."""
    center_freq_hz: PositiveFloat | None = None
    uri: str = Field(min_length=1)
    artifact_sha256: Sha256Hex
    source_note: str = ""


class VenueCoordinateSystem(FrozenModel):
    """The frame in which a venue's metres are read: a flat plane with the origin where the venue
    says, and the picture drawn under the venue in the console's two-dimensional view."""

    basemap_uri: str | None = None
    basemap_sha256: Sha256Hex | None = None
    origin_note: str = ""


class TwinVenue(FrozenModel):
    """A place to simulate, as a document of its own: its bounds in metres, what stands in it,
    and what of it belongs to a ``Live Site``.

    ``bounds_m`` is ``[min_x, max_x, min_y, max_y, min_z, max_z]``. An obstacle is
    ``site_locked`` exactly when ``site_boundary`` lists it among ``locked_obstacle_ids``: the two
    never disagree, so the gateway has one answer to whether an obstacle may be changed.
    """

    venue_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: VenueKind
    seed: NonNegativeInt = 42
    description: str = ""
    bounds_m: tuple[float, float, float, float, float, float]
    coordinate_system: VenueCoordinateSystem = Field(default_factory=VenueCoordinateSystem)
    obstacles: tuple[VenueObstacle, ...] = ()
    scenery: tuple[VenueSceneryItem, ...] = ()
    gltf_assets: tuple[GltfAssetRef, ...] = ()
    routes: tuple[VenueRoute, ...] = ()
    site_boundary: SiteBoundaryConfig = Field(default_factory=SiteBoundaryConfig)
    precomputed_fields: tuple[PrecomputedFieldRef, ...] = ()

    @model_validator(mode="after")
    def _its_bounds_enclose_a_place(self) -> Self:
        min_x, max_x, min_y, max_y, min_z, max_z = self.bounds_m
        lows, highs = (min_x, min_y, min_z), (max_x, max_y, max_z)
        for axis, low, high in zip("xyz", lows, highs, strict=True):
            if not _has_extent(low, high):
                raise ValueError(
                    f"bounds_m: the venue's extent on {axis!r} runs from {low} to {high};"
                    " its minimum must be a finite number below its maximum"
                )
        return self

    @model_validator(mode="after")
    def _its_things_do_not_share_a_name(self) -> Self:
        duplicated = {
            "obstacles": _duplicated(obstacle.obstacle_id for obstacle in self.obstacles),
            "scenery": _duplicated(item.scenery_id for item in self.scenery),
            "routes": _duplicated(route.route_id for route in self.routes),
            "gltf_assets": _duplicated(asset.asset_sha256 for asset in self.gltf_assets),
            "precomputed_fields": _duplicated(field.field_id for field in self.precomputed_fields),
        }
        for section, names in duplicated.items():
            if names:
                raise ValueError(
                    f"the venue's {section} hold duplicate ids, and an id names one thing:"
                    f" {', '.join(names)}"
                )
        return self

    @model_validator(mode="after")
    def _its_boundary_and_its_obstacles_agree(self) -> Self:
        boundary = self.site_boundary
        if not boundary.has_live_site and (
            boundary.locked_node_ids or boundary.locked_obstacle_ids
        ):
            raise ValueError(
                "a venue with no Live Site locks nothing, yet its site_boundary locks:"
                f" {', '.join([*boundary.locked_node_ids, *boundary.locked_obstacle_ids])}"
            )
        locked = set(boundary.locked_obstacle_ids)
        known = {obstacle.obstacle_id for obstacle in self.obstacles}
        missing = sorted(locked - known)
        if missing:
            raise ValueError(
                "site_boundary.locked_obstacle_ids names obstacles the venue does not hold:"
                f" {', '.join(missing)}"
            )
        disagreeing = sorted(
            obstacle.obstacle_id
            for obstacle in self.obstacles
            if obstacle.site_locked != (obstacle.obstacle_id in locked)
        )
        if disagreeing:
            raise ValueError(
                "an obstacle is site_locked exactly when site_boundary.locked_obstacle_ids"
                f" lists it, and for these it is otherwise: {', '.join(disagreeing)}"
            )
        return self


class TwinVenueRef(FrozenModel):
    """One version of a ``TwinVenue``, by the digest of its content."""

    venue_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    sha256: Sha256Hex


# ---------------------------------------------------------------------------
# 2. The scene, its script and its snapshots
# ---------------------------------------------------------------------------


class TimelineAction(FrozenModel):
    """One timed intervention in a scene: a node moved, a base station switched, interference
    injected, or a sample taken, at one virtual time."""

    action_id: str = Field(min_length=1)
    kind: TimelineActionKind
    at_s: NonNegativeFloat
    target_id: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class TwinSceneBundle(FrozenModel):
    """A twin configuration whole: one version of a venue, the scenario run in it, the boundary of
    its ``Live Site``, its script of timed actions and its ``Binding Map``. It is what a scene
    library saves, under the canonical digest of its content.

    Every node the boundary locks and every node a timeline action names is a node of the
    scenario, and no action is scheduled after the scenario ends.
    """

    bundle_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    venue: TwinVenueRef
    scenario: ScenarioSpec
    site_boundary: SiteBoundaryConfig = Field(default_factory=SiteBoundaryConfig)
    timeline_actions: tuple[TimelineAction, ...] = ()
    binding_map: BindingMap = Field(default_factory=BindingMap)

    @model_validator(mode="after")
    def _its_boundary_and_its_script_name_nodes_of_its_scenario(self) -> Self:
        node_ids = set(self.scenario.nodes)
        unknown = sorted(set(self.site_boundary.locked_node_ids) - node_ids)
        if unknown:
            raise ValueError(
                "site_boundary.locked_node_ids names nodes the scenario does not hold:"
                f" {', '.join(unknown)}"
            )
        unknown = sorted({action.target_id for action in self.timeline_actions} - node_ids)
        if unknown:
            raise ValueError(
                "a timeline action is aimed at a node the scenario does not hold:"
                f" {', '.join(unknown)}"
            )
        return self

    @model_validator(mode="after")
    def _its_script_is_distinct_and_falls_within_the_run(self) -> Self:
        duplicated = _duplicated(action.action_id for action in self.timeline_actions)
        if duplicated:
            raise ValueError(
                f"the scene's timeline_actions hold duplicate action_ids: {', '.join(duplicated)}"
            )
        duration_s = self.scenario.duration_s
        late = sorted(
            action.action_id for action in self.timeline_actions if action.at_s > duration_s
        )
        if late:
            raise ValueError(
                "a timeline action is scheduled after the scenario ends, so it would never run:"
                f" {', '.join(late)} (the scenario runs for {duration_s} s)"
            )
        return self


class TwinSnapshot(FrozenModel):
    """The state of a twin session saved at one virtual time: the moment of the playback, the view
    and the parameters as they were, to be restored or downloaded later."""

    snapshot_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    run_id: str | None = None
    sim_time_s: NonNegativeFloat = 0.0
    state: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 3. Playback: a run window by window
# ---------------------------------------------------------------------------


class PrbAllocationEntry(FrozenModel):
    """One span of ``Physical Resource Blocks`` given to one node in one slot of a window."""

    slot_index: NonNegativeInt
    node_id: str = Field(min_length=1)
    link_direction: LinkDirection
    start_prb: NonNegativeInt
    prb_count: PositiveInt


class TerminalWindowSample(FrozenModel):
    """One terminal node over one window of a run, as the playback draws it."""

    node_id: str = Field(min_length=1)
    position_m: tuple[float, float, float]
    serving_node_id: str | None = None
    """The node's ``Serving Base Station``; ``None`` while it is served by none."""
    rsrp_dbm: float | None = None
    sinr_db: float | None = None
    effective_throughput_mbps: NonNegativeFloat = 0.0
    queue_depth: NonNegativeInt = 0
    lost_packets: NonNegativeInt = 0
    retransmissions: NonNegativeInt = 0
    mean_latency_ms: NonNegativeFloat | None = None
    occluded: bool = False
    occluding_obstacle_ids: tuple[str, ...] = ()
    prb_used: NonNegativeInt = 0
    handover_count: NonNegativeInt = 0


class StationWindowSample(FrozenModel):
    """One base station over one window of a run: whether it is on, who it serves and how busy
    it is."""

    node_id: str = Field(min_length=1)
    online: bool = True
    attached_terminals: NonNegativeInt = 0
    downlink_throughput_mbps: NonNegativeFloat = 0.0
    uplink_throughput_mbps: NonNegativeFloat = 0.0
    prb_utilization: Ratio = 0.0
    load: Ratio = 0.0


class HandoverEventRecord(FrozenModel):
    """One ``Cell Handover``: a terminal's ``Serving Base Station`` changing at one virtual time."""

    sim_time_s: NonNegativeFloat
    node_id: str = Field(min_length=1)
    previous_station_id: str | None = None
    """``None`` when the terminal was served by no station before."""
    target_station_id: str = Field(min_length=1)
    reason: str = ""


class PlaybackEventMarker(FrozenModel):
    """A moment of a run that the playback's timeline marks, to jump to."""

    sim_time_s: NonNegativeFloat
    kind: PlaybackEventKind
    node_id: str | None = None
    label: str = ""


class PlaybackNodeInfo(FrozenModel):
    """A node as the playback lists it before the first frame: what it is and where it starts."""

    node_id: str = Field(min_length=1)
    role: NodeRole
    terminal_type: str = ""
    position_m: tuple[float, float, float]
    serving_node_id: str | None = None


class PlaybackFrame(FrozenModel):
    """One statistics window of a run: the network's totals over it, every base station, every
    terminal, and the handovers in it."""

    window_index: NonNegativeInt
    start_s: NonNegativeFloat
    stop_s: float
    """The virtual time the window ends at, which it does not include."""
    network: SimulationMetricsSummary = Field(default_factory=SimulationMetricsSummary)
    stations: tuple[StationWindowSample, ...] = ()
    terminals: tuple[TerminalWindowSample, ...] = ()
    handovers: tuple[HandoverEventRecord, ...] = ()

    @model_validator(mode="after")
    def _its_window_holds_time(self) -> Self:
        if not self.start_s < self.stop_s:
            raise ValueError(
                f"a frame's window starts at {self.start_s} s and must end after that,"
                f" not at {self.stop_s} s"
            )
        return self

    @model_validator(mode="after")
    def _its_nodes_are_named_once(self) -> Self:
        stations = _duplicated(station.node_id for station in self.stations)
        terminals = _duplicated(terminal.node_id for terminal in self.terminals)
        if stations or terminals:
            raise ValueError(
                "a frame names each node once; these node_ids are duplicated among its"
                f" stations: {', '.join(stations) or 'none'}; among its terminals:"
                f" {', '.join(terminals) or 'none'}"
            )
        return self


class PlaybackMeta(FrozenModel):
    """What the playback needs before its first frame: the shape of the run and its static cast."""

    run_id: str = Field(min_length=1)
    scenario_id: str = Field(min_length=1)
    duration_s: PositiveFloat
    window_ms: PositiveInt = 100
    frame_count: NonNegativeInt
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    confidence_level: ConfidenceLevel
    nodes: tuple[PlaybackNodeInfo, ...] = ()
    events: tuple[PlaybackEventMarker, ...] = ()


class PlaybackFramesPage(FrozenModel):
    """One page of a run's frames, read from ``from_idx``."""

    run_id: str = Field(min_length=1)
    from_idx: NonNegativeInt
    limit: PositiveInt
    total_frames: NonNegativeInt
    frames: tuple[PlaybackFrame, ...] = ()
    next_from_idx: NonNegativeInt | None = None
    """Where the page after this one starts; ``None`` when this is the last."""


class PlaybackDetailResponse(FrozenModel):
    """The detail of one node in one window: its ``Physical Resource Blocks`` slot by slot and its
    packets one by one, read only when asked for."""

    run_id: str = Field(min_length=1)
    window_idx: NonNegativeInt
    node_id: str = Field(min_length=1)
    prb_allocations: tuple[PrbAllocationEntry, ...] = ()
    packets: tuple[PacketEventRecord, ...] = ()


# ---------------------------------------------------------------------------
# 4. Coverage fields, their calibration and the analyses of a scene
# ---------------------------------------------------------------------------


class CoverageGridSpec(FrozenModel):
    """A rectangular grid of points at one height over a venue, at which a coverage field is
    given. ``bounds_m`` is ``[min_x, min_y, max_x, max_y]``."""

    bounds_m: tuple[float, float, float, float]
    step_m: PositiveFloat
    height_m: float = 1.5
    method: CoverageMethod = "builtin_ray_caster"

    @model_validator(mode="after")
    def _its_bounds_enclose_an_area(self) -> Self:
        min_x, min_y, max_x, max_y = self.bounds_m
        if not (_has_extent(min_x, max_x) and _has_extent(min_y, max_y)):
            raise ValueError(
                f"bounds_m: a coverage grid covers from ({min_x}, {min_y}) to ({max_x}, {max_y});"
                " on each axis the minimum must be a finite number below the maximum"
            )
        return self


class CoverageFieldResponse(FrozenModel):
    """A ``Coverage Field`` over a grid: one value per point, a row for every step in ``y``
    starting at ``min_y``, and in a row one value for every step in ``x`` starting at ``min_x``."""

    field_id: str = Field(min_length=1)
    venue_id: str = Field(min_length=1)
    venue_version: str = Field(min_length=1)
    run_id: str | None = None
    grid: CoverageGridSpec
    source: CoverageFieldSource
    metric: str = "rsrp_dbm"
    unit: str = "dBm"
    values: tuple[tuple[float, ...], ...]
    confidence_level: ConfidenceLevel
    artifact_sha256: Sha256Hex | None = None

    @field_validator("values")
    @classmethod
    def _its_values_form_one_table(
        cls, values: tuple[tuple[float, ...], ...]
    ) -> tuple[tuple[float, ...], ...]:
        if not _is_a_table(values):
            raise ValueError(
                "values holds a row for every step in y and, in each row, one value for every"
                " step in x: it is empty, or its rows differ in length"
            )
        return values


class CoverageDeltaResponse(FrozenModel):
    """A coverage field against the baseline it was set from: at every point, the field minus the
    baseline, in dB."""

    baseline_field_id: str = Field(min_length=1)
    field_id: str = Field(min_length=1)
    grid: CoverageGridSpec
    delta_db: tuple[tuple[float, ...], ...]
    mean_delta_db: float
    min_delta_db: float
    max_delta_db: float

    @field_validator("delta_db")
    @classmethod
    def _its_values_form_one_table(
        cls, values: tuple[tuple[float, ...], ...]
    ) -> tuple[tuple[float, ...], ...]:
        if not _is_a_table(values):
            raise ValueError(
                "delta_db holds a row for every step in y and, in each row, one value for every"
                " step in x: it is empty, or its rows differ in length"
            )
        return values


class BiasRegressionRequest(FrozenModel):
    """A request to fit how far a coverage field is from a measured walk, and so to calibrate it."""

    venue_id: str = Field(min_length=1)
    field_id: str = Field(min_length=1)
    asset_id: str = Field(min_length=1)
    """The ``Collected Data Asset`` that holds the measured walk."""
    asset_version: str = Field(min_length=1)
    binding_map: BindingMap = Field(default_factory=BindingMap)


class BiasRegressionResponse(FrozenModel):
    """A fitted offset between a model's field and a measured walk: the field is a multiple of
    the measurement plus a constant, as far as the points allow one to say."""

    field_id: str = Field(min_length=1)
    sample_count: NonNegativeInt
    intercept_db: float
    slope: float
    r_squared: float | None = None
    """``None`` when there are too few distinct points for the fit to have one."""
    mae_db: NonNegativeFloat
    rmse_db: NonNegativeFloat
    corrected_field_id: str | None = None
    """The field with the fitted offset applied, when one was made."""
    confidence_level: ConfidenceLevel


class StationRecommendationRequest(FrozenModel):
    """A request for the best set of base stations to leave on in a scene."""

    session_id: str = Field(min_length=1)
    candidate_station_ids: tuple[str, ...] = ()
    """The stations that may be switched off; none names every station of the scene."""
    min_rsrp_dbm: float = -100.0
    """A point is covered where the field is at least this."""
    target_coverage_ratio: Ratio = 0.95
    min_effective_throughput_mbps: NonNegativeFloat = 0.0
    max_combinations: PositiveInt = 1024


class StationCombinationCandidate(FrozenModel):
    """One set of base stations left on, and how the scene does with it."""

    station_ids: tuple[str, ...] = ()
    coverage_ratio: Ratio
    mean_effective_throughput_mbps: NonNegativeFloat
    mean_rsrp_dbm: float | None = None
    score: float
    feasible: bool = True
    is_estimate: bool = True
    """``True`` while the numbers are an estimate rather than those of a run."""


class StationRecommendationResponse(FrozenModel):
    """The sets of base stations considered, best first, and the one recommended."""

    candidates: tuple[StationCombinationCandidate, ...] = ()
    recommended: StationCombinationCandidate | None = None
    combinations_evaluated: NonNegativeInt
    is_estimate: bool = True


class CorrelationFactor(FrozenModel):
    """One possible cause of a change in a metric, and how much it lines up with it."""

    kind: CorrelationFactorKind
    correlation: Annotated[float, Field(ge=-1.0, le=1.0)]
    contribution: Ratio = 0.0
    node_id: str | None = None
    explanation: str = ""


class CorrelationAnalysisResponse(FrozenModel):
    """Why a metric moved between two runs: the factors considered, and the one that explains
    most of it."""

    run_id: str = Field(min_length=1)
    baseline_run_id: str | None = None
    node_id: str | None = None
    window_idx: NonNegativeInt | None = None
    metric: str = ""
    factors: tuple[CorrelationFactor, ...] = ()
    primary_factor: CorrelationFactorKind | None = None
    summary: str = ""


# ---------------------------------------------------------------------------
# 5. Algorithms benchmarked against one another
# ---------------------------------------------------------------------------


class AlgorithmMetric(FrozenModel):
    """One number of an algorithm's result, and where it comes from: measured on this host,
    modelled by the algorithm's own script, or taken from an archived curve."""

    value: float
    origin: AlgorithmValueOrigin
    unit: str = ""


class AlgorithmCurve(FrozenModel):
    """One line of a benchmark chart: its values, and where they come from."""

    values: tuple[float, ...]
    origin: AlgorithmValueOrigin
    unit: str = ""
    label: str = ""


class AlgorithmPipelineStep(FrozenModel):
    """One step of an algorithm's pipeline: what it was given, what it produced and how long it
    took, each by digest where there is one."""

    step_id: str = Field(min_length=1)
    index: NonNegativeInt
    label: str = ""
    status: AlgorithmStepStatus = "succeeded"
    input_sha256: Sha256Hex | None = None
    output_sha256: Sha256Hex | None = None
    elapsed_ms: NonNegativeFloat = 0.0


class AlgorithmBenchmarkInput(FrozenModel):
    """What an algorithm is run on: the data of a run, of a venue, or a dataset named by its
    digest, and the seed to run it from."""

    run_id: str | None = None
    venue_id: str | None = None
    dataset_uri: str | None = None
    dataset_sha256: Sha256Hex | None = None
    seed: NonNegativeInt = 42


class AlgorithmBenchmarkResult(FrozenModel):
    """What one algorithm made of one input. Every number says whether it was measured or
    modelled, and ``provenance`` says where the algorithm's implementation comes from."""

    algorithm_id: str = Field(min_length=1)
    algorithm_version: str = Field(min_length=1)
    provenance: str = ""
    metrics: dict[str, AlgorithmMetric] = Field(default_factory=dict)
    curves: dict[str, AlgorithmCurve] = Field(default_factory=dict)
    pipeline: tuple[AlgorithmPipelineStep, ...] = ()
    params: dict[str, Any] = Field(default_factory=dict)
    input: AlgorithmBenchmarkInput = Field(default_factory=AlgorithmBenchmarkInput)
    elapsed_ms: NonNegativeFloat = 0.0
    confidence_level: ConfidenceLevel = ConfidenceLevel.MODEL_ASSUMPTION


class AlgorithmSummary(FrozenModel):
    """An algorithm as the comparison page lists it and draws its parameter controls from."""

    plugin_id: str = Field(min_length=1)
    plugin_version: str = Field(min_length=1)
    algorithm_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    provenance: str = ""
    param_schema: dict[str, Any] = Field(default_factory=dict)
    metric_names: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# 6. The words the console uses
# ---------------------------------------------------------------------------


#: The canonical term of the person signed in to the platform, and of the terminal it never names.
HUMAN_TERM = "User"
TERMINAL_TERM = "Terminal Node"

#: What the signed-in human alone may be called. Compared after trimming and without regard to
#: letter case.
RESERVED_HUMAN_LABELS = frozenset({"用户", "user"})

#: A label that ends with one of these calls what it names a user, as ``步行用户`` or
#: ``High-Speed User`` does.
_HUMAN_SUFFIX = re.compile(r"(?:用户|user)s?$")


def _not_blank(text: str) -> str:
    if not text.strip():
        raise ValueError("a name or a label is not blank")
    return text


#: A canonical term as a profile names it.
TermName = Annotated[str, AfterValidator(_not_blank)]
#: One label a vocabulary gives a term.
Alias = Annotated[str, AfterValidator(_not_blank)]


class TerminologyProfile(FrozenModel):
    """A named vocabulary: for each canonical term, what a subject's own words call it.

    ``User`` means the person signed in to the platform, in every vocabulary. So ``用户`` and
    ``User`` are labels of that term alone, and the ``Terminal Node`` is never called a user: a
    subject's word for a walking terminal is written so that it cannot be read as one, as
    ``步行终端（原称：步行用户）`` is.
    """

    profile_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    aliases: dict[TermName, tuple[Alias, ...]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _only_the_signed_in_human_is_called_a_user(self) -> Self:
        for term, aliases in self.aliases.items():
            for alias in aliases:
                label = alias.strip().casefold()
                if term == HUMAN_TERM:
                    continue
                if label in RESERVED_HUMAN_LABELS:
                    raise ValueError(
                        f"the alias {alias!r} for {term!r} names that term as the signed-in human:"
                        f" 用户 and User, in any letter case, are labels of {HUMAN_TERM!r} alone"
                    )
                if term == TERMINAL_TERM and _HUMAN_SUFFIX.search(label):
                    raise ValueError(
                        f"the alias {alias!r} for {TERMINAL_TERM!r} calls a terminal a user:"
                        f" {HUMAN_TERM!r} is the signed-in human alone. A subject's own word for"
                        " it is written as what it is, as '步行终端（原称：步行用户）'"
                    )
        return self


# ---------------------------------------------------------------------------
# 7. A live edit and its recomputation
# ---------------------------------------------------------------------------


class LiveEditPatch(FrozenModel):
    """One change made to a scene as it runs: a field of one thing set, or a thing added or
    removed."""

    target_kind: LiveEditTarget
    target_id: str = Field(min_length=1)
    field: str = ""
    """The field set; empty when a thing is added or removed."""
    op: LiveEditOp = "set"
    value: Any = None

    @model_validator(mode="after")
    def _a_set_field_names_the_field(self) -> Self:
        if self.op == "set" and not self.field.strip():
            raise ValueError("an edit that sets a value names the field it sets in 'field'")
        return self


class TwinLiveEditRequest(FrozenModel):
    """One edit of a running twin session, and the exact recomputation it asks for.

    ``edit_seq`` counts a session's edits from one, and each edit carries a number greater than
    the last: an edit that arrives after a later one has superseded it is not recomputed.
    """

    session_id: str = Field(min_length=1)
    edit_seq: PositiveInt
    base_run_id: str = Field(min_length=1)
    edit_time_s: NonNegativeFloat
    delta_patch: tuple[LiveEditPatch, ...] = Field(min_length=1)
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF


class TwinLiveEditEstimateResponse(FrozenModel):
    """What is answered at once to an edit: the estimate of its effect, and the exact
    recomputation queued to replace it."""

    session_id: str = Field(min_length=1)
    edit_seq: PositiveInt
    job_id: str = Field(min_length=1)
    superseded_job_ids: tuple[str, ...] = ()
    """The recomputations of earlier edits that this edit made unnecessary, and that were
    cancelled for it."""
    resumed_from_s: NonNegativeFloat | None = None
    """The virtual time of the checkpoint the exact recomputation resumes from; ``None`` when it
    starts from the beginning."""
    estimate: dict[str, Any] = Field(default_factory=dict)


class TwinRecomputeResponse(FrozenModel):
    """How the exact recomputation of one edit stands, or stood."""

    session_id: str = Field(min_length=1)
    edit_seq: PositiveInt
    job_id: str = Field(min_length=1)
    status: JobStatus
    run_id: str | None = None
    """The run holding the exact results, once there is one."""
    base_run_id: str | None = None
    resumed_from_s: NonNegativeFloat | None = None
    error_code: str | None = None
    error_message: str = ""


# ---------------------------------------------------------------------------
# 8. The job pipeline and the engine backends
# ---------------------------------------------------------------------------


class JobStageEvent(FrozenModel):
    """One call record of the job pipeline: one stage of one job, when it ran, for how long, and
    what it was given and answered. The summaries are redacted."""

    event_id: PositiveInt
    job_id: str = Field(min_length=1)
    run_id: str | None = None
    trace_id: str = ""
    stage: JobStageName
    status: JobStageStatus
    api_path: str = ""
    started_at: str = Field(min_length=1)
    """When the stage began, as UTC ISO-8601 text."""
    finished_at: str | None = None
    elapsed_ms: NonNegativeFloat | None = None
    request_summary: dict[str, Any] = Field(default_factory=dict)
    response_summary: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _a_stage_that_ended_says_when_and_how_long(self) -> Self:
        ended = self.status != "started"
        if ended != (self.finished_at is not None) or ended != (self.elapsed_ms is not None):
            what = "has not ended and" if not ended else "ended and"
            raise ValueError(
                f"a stage that {what} must{' not' if not ended else ''} give finished_at and"
                " elapsed_ms together"
            )
        return self


class SchedulerControlPatch(FrozenModel):
    """What an Administrator changes about the job scheduler. A field left out is left as it is;
    one of them is given."""

    max_job_workers: PositiveInt | None = None
    paused: bool | None = None

    @model_validator(mode="after")
    def _it_changes_something(self) -> Self:
        if self.max_job_workers is None and self.paused is None:
            raise ValueError(
                "a scheduler control patch gives max_job_workers, paused or both: one that gives"
                " neither changes nothing"
            )
        return self


class SchedulerControlStatus(FrozenModel):
    """The job scheduler as it stands: how many jobs it runs at once, whether it takes new ones,
    and how many are waiting."""

    max_job_workers: PositiveInt
    paused: bool = False
    jobs_pending: NonNegativeInt
    jobs_running: NonNegativeInt
    gpu_worker_slots: PositiveInt
    gpu_slots_in_use: NonNegativeInt | None = None


class EngineBackendStatus(FrozenModel):
    """Whether one engine backend can be run on this host, and why it cannot when it cannot."""

    backend: EngineBackendKind
    available: bool
    reason: str | None = None
    """Why the backend cannot be run, as ``docker_image_not_found``; ``None`` when it can."""
    image_digest: str | None = None
    engine_capability_api: str | None = None

    @model_validator(mode="after")
    def _a_backend_that_cannot_run_says_why(self) -> Self:
        if not self.available and self.reason is None:
            raise ValueError(
                "an engine backend that cannot be run on this host gives the reason in 'reason'"
            )
        return self
