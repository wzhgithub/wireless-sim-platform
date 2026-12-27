"""``MaterializedPlugin``: the built-in 3D geometric ray caster for a venue's buildings.

Where the buildings of a venue are to block radio waves, every path between a transmitter and a
receiver is traced through the venue's geometry. :func:`trace_ray_occlusion` is the pure helper
that does this for one ray: it finds which of the venue's obstacles the segment between two points
crosses, and what crossing them costs the wave.

A ``box`` is centred on its position and turned by its rotation; a ``cylinder`` stands on the same
centre, with the diameter of its first two extents and the height of the third; a ``polygon`` is
the area inside its footprint in the venue's own plane, raised from the height of its position by
its third extent. (These are the rules of ``VenueObstacle``.)

What a blocked path costs
-------------------------
Crossing a body costs its ``attenuation_db``. A blocked path can also go *around* a body instead:
over its top edge, where the wave bends and loses the knife-edge diffraction loss for that edge.
The wave takes the cheaper of the two, so the loss of a blocked path is::

    min(sum of the attenuation of every body crossed,
        knife-edge loss over the most obstructing edge among them)

A body with no attenuation (glass) therefore costs nothing, however it is crossed, and a very
opaque tower far from both ends is gone around rather than gone through. The loss is added to the
large-scale path loss of the distance, free space by default or log distance.

:class:`GeometryPropagationMaterializer` writes the result as a ``CHANNEL_TRACE_TENSOR``, one row
per directed link and sample time, whose ``path_loss_db`` is the whole loss. The trace is the
authority for a ``MEASURED_LOSS_TRACE`` Radio Interface, so a scenario that binds the plugin pairs
it with a passthrough propagation model (ADR-0006). The format has a column for the whole loss
only, so what each blocked sample met is recorded beside it, in the file's metadata.

A link whose end moves
----------------------
An end of a link may move: ``src_mobility`` or ``dst_mobility`` names the end's mobility as a
scenario names it for a node, and the end's position in the link is where the route starts. The
link is then traced again at every sample time, from where the end stands at that instant, and the
trace carries a loss per sample time. The route is ``mob.waypoints.v1`` — corners, a speed, a
closed loop and a dwell — and the place of the end is computed by the engine's own mobility
(:class:`wsim.engine_ref.primitives.WaypointMobility`), so the trace follows a terminal to where
the run itself will find it. A link whose ends stand still is traced once, as before.

The places and the mobilities of a link are a copy of the scenario's: each end's position is its
node's ``position_m``, and its mobility the one of the node's ``Node Profile``, written as that
profile writes it. The tracer follows the copy and never reads the node, so the two are changed
together — and the compiler refuses a traced link whose copy differs from the node
(:func:`wsim.compiler.semantics.check_traced_links`): one whose end is not where its node stands,
or that holds an end still, or moves it by another route, than the node's profile does. A node
moved in any other way than by ``mob.waypoints.v1`` cannot be traced where it stands.

Determinism: the ray caster is a pure function of the geometry and the frequency. It reads no
clock, draws no random number and uses no accelerator, so the same venue gives the same trace —
and the same ``sha256`` — on every host. That is what lets it stand in for Sionna RT where that is
not installed (:mod:`plugins_examples.sionna_rt_adapter`).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
from pydantic import ValidationError

from wsim.contracts import (
    CollectedDataAsset,
    DeterministicRng,
    MaterializedIrKind,
    ModelSpecRef,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    VenueObstacle,
    sha256_canonical,
)
from wsim.engine_ref.primitives import MobilityModel, build_mobility
from wsim.materializer import IR_SCHEMA_VERSION, ir_arrow_schema

#: ``plugin_id`` of the materializer, for the manifest and the plugin registry.
PLUGIN_ID = "plugins_examples.geometry_propagation"
#: The version of the manifest: this tracer's own, not the version every official plugin shares.
#: A plugin whose manifest changes takes a version of its own, since a store keeps one manifest to
#: a ``(plugin_id, version)``: 1.0.0 traced a link whose ends stood still, 1.1.0 one whose end
#: walks (``src_mobility``, ``dst_mobility``), and a store seeded by the earlier build keeps both.
PLUGIN_VERSION = "1.1.0"
#: What a trace's file metadata says computed it: this ray caster.
BUILTIN_METHOD = "builtin_ray_caster"
#: File-metadata key that names who computed a trace: this ray caster or ``sionna_rt``.
METHOD_METADATA_KEY = "wsim.propagation_method"
#: File-metadata key holding, as canonical JSON, what each blocked sample met.
OCCLUSIONS_METADATA_KEY = "wsim.geometry_occlusions"
#: Carrier frequency a ray is cast at when none is given.
DEFAULT_FREQUENCY_HZ = 2.4e9
#: The mobility a link's end may follow: a route and a speed, as ``mob.waypoints.v1`` names them.
MOVING_END_MOBILITY = "mob.waypoints.v1"

_SPEED_OF_LIGHT_MPS = 299_792_458.0
_POSITION = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_NAME = {"type": "string", "minLength": 1}
#: The mobility of a link's end: the parameters of ``mob.waypoints.v1``, as a scenario names them.
_MOBILITY = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "version"],
    "properties": {
        "type": {"const": MOVING_END_MOBILITY},
        "version": {"const": "1.0.0"},
        "params": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "waypoints_m": {
                    "type": "array",
                    "minItems": 2,
                    "items": _POSITION,
                    "description": "The corners of the route, each as [x, y, z] in metres from"
                    " the end's position in the link, which is where the route starts.",
                },
                "speed_mps": {"type": "number", "minimum": 0},
                "closed_loop": {"type": "boolean"},
                "dwell_s": {"type": "number", "minimum": 0},
            },
        },
    },
    "description": "The mobility of a moving end; without it the end stands where the link places"
    " it.",
}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["links", "frequency_hz", "sample_times_s"],
    "properties": {
        "links": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "src_node_id",
                    "src_interface_id",
                    "dst_node_id",
                    "dst_interface_id",
                    "src_position_m",
                    "dst_position_m",
                ],
                "properties": {
                    "src_node_id": _NAME,
                    "src_interface_id": {"type": "string"},
                    "dst_node_id": _NAME,
                    "dst_interface_id": {"type": "string"},
                    "src_position_m": {**_POSITION, "description": "Where the source stands."},
                    "dst_position_m": {**_POSITION, "description": "Where the receiver stands."},
                    "src_mobility": _MOBILITY,
                    "dst_mobility": _MOBILITY,
                },
            },
        },
        "obstacles": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["obstacle_id", "position_m", "size_m"],
                "properties": {
                    "obstacle_id": _NAME,
                    "name": {"type": "string"},
                    "shape": {"enum": ["box", "polygon", "cylinder"]},
                    "position_m": _POSITION,
                    "size_m": {
                        "type": "array",
                        "items": {"type": "number", "exclusiveMinimum": 0},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                    "rotation_deg": _POSITION,
                    "footprint_m": {
                        "oneOf": [
                            {"type": "null"},
                            {
                                "type": "array",
                                "minItems": 3,
                                "items": {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "minItems": 2,
                                    "maxItems": 2,
                                },
                            },
                        ]
                    },
                    "material": {"type": "string"},
                    "attenuation_db": {"type": "number", "minimum": 0},
                    "editable": {"type": "boolean"},
                    "site_locked": {"type": "boolean"},
                },
            },
            "description": "The venue's obstacles, each as a VenueObstacle.",
        },
        "frequency_hz": {"type": "number", "exclusiveMinimum": 0},
        "sample_times_s": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "number", "minimum": 0},
        },
        "path_loss_model": {
            "enum": ["free_space", "log_distance"],
            "description": "The large-scale loss of the distance the bodies' cost is added to.",
        },
        "exponent": {"type": "number", "minimum": 1.0, "maximum": 6.0},
        "reference_distance_m": {
            "type": "number",
            "exclusiveMinimum": 0,
            "description": "Distance the log-distance loss is referred to, and the shortest"
            " distance either loss is taken at.",
        },
        "diffraction": {
            "type": "boolean",
            "description": "false charges a blocked path the full attenuation of what it crosses,"
            " with no way around.",
        },
    },
}

DEFAULTS: dict[str, Any] = {
    "obstacles": (),
    "path_loss_model": "free_space",
    "exponent": 3.0,
    "reference_distance_m": 1.0,
    "diffraction": True,
}


# ---------------------------------------------------------------------------
# One ray against the venue's obstacles
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RayOcclusionResult:
    """What the segment from one point to another meets, and what meeting it costs."""

    occluded: bool
    """Whether the segment crosses any obstacle at all."""
    occluding_obstacle_ids: tuple[str, ...]
    """Every obstacle the segment crosses, once each, in id order."""
    total_attenuation_db: float
    """What the obstacles cost the wave: the cheaper of going through them and going around."""
    penetration_db: float = 0.0
    """What going through them costs: the attenuation of every obstacle crossed, summed."""
    diffraction_db: float = 0.0
    """What going around them costs: the knife-edge loss over the most obstructing edge."""


def trace_ray_occlusion(
    p0: npt.ArrayLike,
    p1: npt.ArrayLike,
    obstacles: Sequence[VenueObstacle | Mapping[str, Any] | _Body],
    *,
    frequency_hz: float = DEFAULT_FREQUENCY_HZ,
    diffraction: bool = True,
) -> RayOcclusionResult:
    """Trace the segment from ``p0`` to ``p1`` through ``obstacles``.

    ``obstacles`` are the venue's own ``VenueObstacle`` objects, or the same as mappings. The
    diffraction loss is that of a wave at ``frequency_hz``.

    Raises :class:`~wsim.contracts.errors.SchemaValidationError` for an endpoint that is not
    three finite coordinates, or a frequency that is not a finite positive number: a ray through
    a point that is NaN lies nowhere, and would meet bodies a hundred metres away.
    """
    start, end = _point(p0, "p0"), _point(p1, "p1")
    _frequency(frequency_hz)
    # A body named twice is one body, and is crossed once.
    bodies = list({body.obstacle_id: body for body in map(_body, obstacles)}.values())
    if not np.any(end - start):
        return RayOcclusionResult(False, (), 0.0)
    heading = end - start
    length = float(np.linalg.norm(heading))
    crossed = [
        (body, span) for body in bodies if (span := body.crossing(start, heading)) is not None
    ]
    if not crossed:
        return RayOcclusionResult(False, (), 0.0)
    penetration = sum(body.attenuation_db for body, _ in crossed)
    wavelength_m = _SPEED_OF_LIGHT_MPS / frequency_hz

    def over_the_top_edge(body: _Body, span: tuple[float, float]) -> float:
        middle = _crossing_middle(span, start, heading)
        near_m = max(float(np.linalg.norm(middle - start)), 1e-9)
        far_m = max(length - near_m, 1e-9)
        return knife_edge_loss_db(body.top_z - float(middle[2]), near_m, far_m, wavelength_m)

    diffraction_db = max((over_the_top_edge(body, span) for body, span in crossed), default=0.0)
    around = diffraction_db if diffraction else math.inf
    return RayOcclusionResult(
        occluded=True,
        occluding_obstacle_ids=tuple(sorted({body.obstacle_id for body, _ in crossed})),
        total_attenuation_db=float(min(penetration, around)),
        penetration_db=float(penetration),
        diffraction_db=float(diffraction_db),
    )


def knife_edge_loss_db(height_m: float, near_m: float, far_m: float, wavelength_m: float) -> float:
    """Loss over the edge of a knife-edge obstacle that stands ``height_m`` above the line from a
    point ``near_m`` before it to a point ``far_m`` beyond it (ITU-R P.526)."""
    if wavelength_m <= 0.0 or near_m <= 0.0 or far_m <= 0.0:
        return math.inf  # an end of the path is at the edge: there is no getting around it
    nu = height_m * math.sqrt(2.0 / wavelength_m * (1.0 / near_m + 1.0 / far_m))
    if nu <= -0.78:
        return 0.0  # the line clears the edge: the edge costs nothing
    return 6.9 + 20.0 * math.log10(math.sqrt((nu - 0.1) ** 2 + 1.0) + nu - 0.1)


# ---------------------------------------------------------------------------
# The ends of a link, and where a moving one stands
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkEnd:
    """One end of a link of the parameters: where the link places it, and how it leaves there.

    Without a mobility the end stands where the link places it at every sample time. With one, the
    place at an instant is the engine's own for that mobility — ``mob.waypoints.v1``, whose corners
    are offsets from the position the link gives, which is where the route starts.
    """

    position_m: npt.NDArray[np.float64]
    mobility: MobilityModel | None = None

    @classmethod
    def of(cls, link: Mapping[str, Any], end: str) -> LinkEnd:
        """The ``"src"`` or ``"dst"`` end of ``link``.

        Raises :class:`~wsim.contracts.errors.SchemaValidationError` for a place that is not three
        finite coordinates, or for a mobility that is not a waypoint route.
        """
        position = _point(link[f"{end}_position_m"], f"{end}_position_m")
        named = link.get(f"{end}_mobility")
        if named is None:
            return cls(position)
        if not isinstance(named, Mapping) or named.get("type") != MOVING_END_MOBILITY:
            raise _refused(
                f"{end}_mobility",
                named.get("type") if isinstance(named, Mapping) else named,
                f"must name the mobility {MOVING_END_MOBILITY}",
            )
        return cls(position, build_mobility(ModelSpecRef.model_validate(named)))

    def where_at(self, sim_time_s: float) -> npt.NDArray[np.float64]:
        """Where the end stands at ``sim_time_s``."""
        if self.mobility is None:
            return self.position_m
        return np.asarray(self.mobility.position_m(self.position_m, sim_time_s), dtype=np.float64)


def link_ends(link: Mapping[str, Any]) -> tuple[LinkEnd, LinkEnd]:
    """The source and the destination of ``link``, as :class:`LinkEnd` sees them."""
    return LinkEnd.of(link, "src"), LinkEnd.of(link, "dst")


def end_moves(link: Mapping[str, Any]) -> bool:
    """Whether an end of ``link`` leaves the place the link gives it."""
    return any(key in link for key in ("src_mobility", "dst_mobility"))


def _traced(
    link: Mapping[str, Any],
    times: Sequence[float],
    bodies: Sequence[_Body],
    *,
    frequency_hz: float,
    diffraction: bool,
) -> Iterator[tuple[float, float, RayOcclusionResult]]:
    """``(sim_time_s, distance_m, what the ray met)`` for ``link`` at every sample time.

    A link whose ends stand still is cast once, and its loss is every sample's. A link an end of
    which moves is cast again at each sample time, between the places the ends hold at that
    instant.
    """
    source, destination = link_ends(link)
    if not end_moves(link):
        distance_m, result = _cast(
            source.position_m, destination.position_m, bodies, frequency_hz, diffraction
        )
        return ((value, distance_m, result) for value in times)
    return (
        (
            value,
            *_cast(
                source.where_at(value),
                destination.where_at(value),
                bodies,
                frequency_hz,
                diffraction,
            ),
        )
        for value in times
    )


def _cast(
    source: npt.ArrayLike,
    destination: npt.ArrayLike,
    bodies: Sequence[_Body],
    frequency_hz: float,
    diffraction: bool,
) -> tuple[float, RayOcclusionResult]:
    """The distance between two places, and what the ray between them meets."""
    start, end = _point(source, "src_position_m"), _point(destination, "dst_position_m")
    distance_m = float(np.linalg.norm(end - start))
    return distance_m, trace_ray_occlusion(
        start, end, bodies, frequency_hz=frequency_hz, diffraction=diffraction
    )


def _point(value: npt.ArrayLike, name: str) -> npt.NDArray[np.float64]:
    """A point in the venue: three finite numbers, ``x``, ``y`` and ``z``."""
    try:
        coordinates = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise _refused(name, value, "must be three finite coordinates") from error
    if coordinates.shape != (3,) or not bool(np.all(np.isfinite(coordinates))):
        raise _refused(name, value, "must be three finite coordinates")
    return coordinates


def _frequency(frequency_hz: float) -> float:
    """A carrier frequency that is a finite positive number of hertz."""
    if isinstance(frequency_hz, bool) or not isinstance(frequency_hz, (int, float)):
        raise _refused("frequency_hz", frequency_hz, "must be a finite positive number")
    if not math.isfinite(frequency_hz) or frequency_hz <= 0.0:
        raise _refused("frequency_hz", frequency_hz, "must be a finite positive number")
    return float(frequency_hz)


def _finite(value: Any, name: str, *, at_least: float | None = None) -> float:
    """A parameter that must be a finite number, and no smaller than ``at_least`` when given."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refused(name, value, "must be a finite number")
    if not math.isfinite(value) or (at_least is not None and value < at_least):
        raise _refused(name, value, "must be a finite number")
    return float(value)


def _refused(name: str, value: Any, what: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"parameter '{name}' {what}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": name},
    )


def _body(obstacle: VenueObstacle | Mapping[str, Any] | _Body) -> _Body:
    """The obstacle as the ray caster works with it."""
    if isinstance(obstacle, _Body):
        return obstacle
    try:
        model = (
            obstacle
            if isinstance(obstacle, VenueObstacle)
            else VenueObstacle.model_validate(obstacle)
        )
    except ValidationError as error:
        raise SchemaValidationError(
            "an obstacle of the venue is not a VenueObstacle: "
            + "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])} {item['msg']}"
                for item in error.errors()
            ),
            details={"reason": "invalid_obstacle"},
        ) from error
    return _Body.of(model)


@dataclass(frozen=True)
class _Body:
    """One obstacle of a venue, in the frame its own rotation gives it."""

    obstacle_id: str
    shape: str
    centre: npt.NDArray[np.float64]
    half: npt.NDArray[np.float64]
    inverse_rotation: npt.NDArray[np.float64]
    footprint: npt.NDArray[np.float64] | None
    z_low: float
    z_high: float
    top_z: float
    attenuation_db: float

    @classmethod
    def of(cls, obstacle: VenueObstacle) -> _Body:
        centre = np.asarray(obstacle.position_m, dtype=np.float64)
        half = np.asarray(obstacle.size_m, dtype=np.float64) / 2.0
        turn = _rotation_matrix(obstacle.rotation_deg)
        footprint = (
            None
            if obstacle.footprint_m is None
            else np.asarray(obstacle.footprint_m, dtype=np.float64)
        )
        if obstacle.shape == "polygon":
            # A polygon is where its footprint says, between the height of its position and
            # that height plus its third extent; it is not turned.
            low, high, top = (
                float(centre[2]),
                float(centre[2] + 2.0 * half[2]),
                float(centre[2] + 2.0 * half[2]),
            )
        else:
            low, high = float(centre[2] - half[2]), float(centre[2] + half[2])
            reach = np.abs(turn[2]) @ half  # how far the turned body reaches above its centre
            if obstacle.shape == "cylinder":
                radius = float(min(half[0], half[1]))
                reach = abs(float(turn[2, 2])) * float(half[2]) + radius * math.hypot(
                    float(turn[2, 0]), float(turn[2, 1])
                )
            top = float(centre[2] + reach)
        return cls(
            obstacle_id=obstacle.obstacle_id,
            shape=str(obstacle.shape),
            centre=centre,
            half=half,
            inverse_rotation=turn.T,
            footprint=footprint,
            z_low=low,
            z_high=high,
            top_z=top,
            attenuation_db=float(obstacle.attenuation_db),
        )

    def crossing(
        self, start: npt.NDArray[np.float64], heading: npt.NDArray[np.float64]
    ) -> tuple[float, float] | None:
        """Where, as two fractions of the way from ``start`` along ``heading``, the segment is
        inside the body; ``None`` when it never is."""
        if self.shape == "polygon":
            assert self.footprint is not None
            return _polygon_crossing(self.footprint, self.z_low, self.z_high, start, heading)
        origin = self.inverse_rotation @ (start - self.centre)
        direction = self.inverse_rotation @ heading
        if self.shape == "cylinder":
            return _cylinder_crossing(self.half, origin, direction)
        return _box_crossing(self.half, origin, direction)


def _crossing_middle(
    span: tuple[float, float], start: npt.NDArray[np.float64], heading: npt.NDArray[np.float64]
) -> npt.NDArray[np.float64]:
    """The point halfway along the part of the segment that is inside the body."""
    return start + 0.5 * (span[0] + span[1]) * heading


def _rotation_matrix(rotation_deg: Sequence[float]) -> npt.NDArray[np.float64]:
    """Rotation about x, then y, then z, by the angles in degrees."""
    rx, ry, rz = (math.radians(float(angle)) for angle in rotation_deg)
    around_x = np.array(
        [[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]]
    )
    around_y = np.array(
        [[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]]
    )
    around_z = np.array(
        [[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]]
    )
    return np.asarray(around_z @ around_y @ around_x, dtype=np.float64)


def _box_crossing(
    half: npt.NDArray[np.float64],
    origin: npt.NDArray[np.float64],
    direction: npt.NDArray[np.float64],
) -> tuple[float, float] | None:
    """Where the segment from ``origin`` along ``direction`` is inside the box whose walls are at
    ``-half`` and ``+half`` on each axis, as fractions of ``direction``; ``None`` if never."""
    enter, leave = 0.0, 1.0
    for axis in range(3):
        if direction[axis] == 0.0:
            if abs(origin[axis]) > half[axis]:
                return None
            continue
        near = (-half[axis] - origin[axis]) / direction[axis]
        far = (half[axis] - origin[axis]) / direction[axis]
        enter = max(enter, min(near, far))
        leave = min(leave, max(near, far))
        if enter >= leave:
            return None
    return enter, leave


def _cylinder_crossing(
    half: npt.NDArray[np.float64],
    origin: npt.NDArray[np.float64],
    direction: npt.NDArray[np.float64],
) -> tuple[float, float] | None:
    """Where the segment is inside the cylinder of radius ``half[0]`` and half-height
    ``half[2]``."""
    radius = float(min(half[0], half[1]))
    span = _box_crossing(np.array([math.inf, math.inf, half[2]]), origin, direction)
    if span is None:
        return None
    enter, leave = span
    ox, oy = float(origin[0]), float(origin[1])
    dx, dy = float(direction[0]), float(direction[1])
    along = dx * dx + dy * dy
    if along == 0.0:  # straight down the axis
        return span if ox * ox + oy * oy <= radius * radius else None
    offset = 2.0 * (ox * dx + oy * dy)
    outside = ox * ox + oy * oy - radius * radius
    discriminant = offset * offset - 4.0 * along * outside
    if discriminant < 0.0:
        return None
    root = math.sqrt(discriminant)
    enter = max(enter, (-offset - root) / (2.0 * along))
    leave = min(leave, (-offset + root) / (2.0 * along))
    return (enter, leave) if enter < leave else None


def _polygon_crossing(
    footprint: npt.NDArray[np.float64],
    z_low: float,
    z_high: float,
    start: npt.NDArray[np.float64],
    heading: npt.NDArray[np.float64],
) -> tuple[float, float] | None:
    """Where the segment is inside the prism over ``footprint`` between ``z_low`` and ``z_high``.

    The footprint may be concave. Where the line of the segment crosses the outline of the
    footprint divides it into stretches that lie inside the footprint and stretches that lie
    outside, alternately, starting from far behind the segment. The segment is inside the prism
    wherever one of those stretches meets both the segment and the slab of the heights.
    """
    middle = (z_low + z_high) / 2.0
    lifted = np.array([start[0], start[1], start[2] - middle])
    slab = _box_crossing(np.array([math.inf, math.inf, (z_high - z_low) / 2.0]), lifted, heading)
    if slab is None:
        return None
    instants: list[float] = []
    count = footprint.shape[0]
    for index in range(count):
        a, b = footprint[index], footprint[(index + 1) % count]
        edge = b - a
        denominator = heading[0] * edge[1] - heading[1] * edge[0]
        if denominator == 0.0:
            continue
        offset = a - start[:2]
        t = (offset[0] * edge[1] - offset[1] * edge[0]) / denominator
        along_edge = (offset[0] * heading[1] - offset[1] * heading[0]) / denominator
        if 0.0 <= along_edge < 1.0:
            instants.append(t)
    instants.sort()
    for inside_from, inside_to in zip(instants[0::2], instants[1::2], strict=False):
        enter, leave = max(0.0, inside_from, slab[0]), min(1.0, inside_to, slab[1])
        if enter < leave:
            return enter, leave
    return None


# ---------------------------------------------------------------------------
# The materializer
# ---------------------------------------------------------------------------


class GeometryPropagationMaterializer:
    """``materialize(params, upstream_assets, rng, out_dir) -> (kind, path, schema version)``.

    Reads the venue's obstacles from ``params["obstacles"]``, casts a ray for every link of
    ``params["links"]`` and writes the loss at every time of ``params["sample_times_s"]``.
    """

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        del upstream_assets, rng  # the geometry decides everything; nothing is drawn
        return self.materialize_into(params, out_dir)

    def materialize_into(
        self, params: dict[str, Any], out_dir: Path, **metadata: str
    ) -> tuple[MaterializedIrKind, Path, str]:
        """Materialize ``params`` and stamp ``metadata`` into the file beside the method's name."""
        options = {**DEFAULTS, **params}
        frequency_hz = _frequency(params["frequency_hz"])
        bodies = [_body(obstacle) for obstacle in options["obstacles"]]
        diffraction = bool(options["diffraction"])
        times = [
            _finite(value, "sample_times_s", at_least=0.0) for value in params["sample_times_s"]
        ]
        reference_m = _finite(options["reference_distance_m"], "reference_distance_m", at_least=0.0)
        if reference_m <= 0.0:
            raise _refused("reference_distance_m", reference_m, "must be greater than 0")
        if options["path_loss_model"] == "log_distance":
            exponent = _finite(options["exponent"], "exponent")
            if not 1.0 <= exponent <= 6.0:
                raise _refused("exponent", exponent, "must lie between 1 and 6")
        schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
        columns: dict[str, list[Any]] = {name: [] for name in schema.names}
        occluded: dict[str, dict[str, Any]] = {}
        for link in params["links"]:
            for value, distance_m, result in _traced(
                link, times, bodies, frequency_hz=frequency_hz, diffraction=diffraction
            ):
                base_db = _base_loss_db(
                    max(distance_m, float(options["reference_distance_m"])), options
                )
                columns["src_node_id"].append(str(link["src_node_id"]))
                columns["src_interface_id"].append(str(link.get("src_interface_id", "")))
                columns["dst_node_id"].append(str(link["dst_node_id"]))
                columns["dst_interface_id"].append(str(link.get("dst_interface_id", "")))
                columns["sim_time_s"].append(value)
                columns["path_loss_db"].append(base_db + result.total_attenuation_db)
                for name in ("sinr_db", "ref_signal_power_dbm", "noise_plus_interference_dbm"):
                    columns[name].append(None)
                for name in (
                    "ref_signal_psd_dbm_per_hz",
                    "noise_plus_interference_psd_dbm_per_hz",
                    "psd_freq_centers_hz",
                    "psd_bin_bandwidth_hz",
                ):
                    columns[name].append(None)
                columns["sample_source"].append("model")
                if result.occluded:
                    name = (
                        f"{link['src_node_id']}/{link.get('src_interface_id', '')}>"
                        f"{link['dst_node_id']}/{link.get('dst_interface_id', '')}@{value}"
                    )
                    occluded[name] = {
                        "occluding_obstacle_ids": list(result.occluding_obstacle_ids),
                        "penetration_db": result.penetration_db,
                        "diffraction_db": result.diffraction_db,
                        "total_attenuation_db": result.total_attenuation_db,
                    }
        table = pa.table(
            {
                name: pa.array(values, type=schema.field(name).type)
                for name, values in columns.items()
            },
            schema=schema,
        )
        stamps = {METHOD_METADATA_KEY: BUILTIN_METHOD, **metadata}
        if occluded:
            stamps[OCCLUSIONS_METADATA_KEY] = json.dumps(
                occluded, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        stamped = table.replace_schema_metadata(
            {key.encode("utf-8"): value.encode("utf-8") for key, value in sorted(stamps.items())}
        )
        path = out_dir / "geometry_channel_trace.parquet"
        write_trace_with_metadata(stamped, path)
        return MaterializedIrKind.CHANNEL_TRACE_TENSOR, path, IR_SCHEMA_VERSION


def write_trace_with_metadata(table: pa.Table, path: Path) -> None:
    """Write a canonical ``CHANNEL_TRACE_TENSOR`` and keep the file-level metadata on ``table``.

    :func:`wsim.materializer.write_ir_parquet` writes the format's own three keys and no others,
    so a trace that says who computed it is written here by the same steps: validated, sorted
    into the canonical row order, and written through the canonical writer.
    """
    from wsim.materializer.ir_formats import (
        CHANNEL_KEY_COLUMNS,
        IR_FORMAT_ID,
        METADATA_FORMAT_KEY,
        METADATA_KIND_KEY,
        METADATA_VERSION_KEY,
        validate_ir_table,
    )
    from wsim.store.parquet import write_canonical_parquet

    validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)
    ordered = table.sort_by([(key, "ascending") for key in (*CHANNEL_KEY_COLUMNS, "sim_time_s")])
    write_canonical_parquet(
        ordered,
        path,
        metadata={
            METADATA_FORMAT_KEY: IR_FORMAT_ID,
            METADATA_KIND_KEY: MaterializedIrKind.CHANNEL_TRACE_TENSOR.value,
            METADATA_VERSION_KEY: IR_SCHEMA_VERSION,
        },
    )


def _base_loss_db(distance_m: float, options: Mapping[str, Any]) -> float:
    reference_m = float(options["reference_distance_m"])
    free_space = 20.0 * math.log10(
        4.0 * math.pi * reference_m * options["frequency_hz"] / _SPEED_OF_LIGHT_MPS
    )
    if options["path_loss_model"] == "log_distance":
        exponent = float(options["exponent"])
        return free_space + 10.0 * exponent * math.log10(distance_m / reference_m)
    return 20.0 * math.log10(
        4.0 * math.pi * distance_m * float(options["frequency_hz"]) / _SPEED_OF_LIGHT_MPS
    )


def geometry_propagation_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the materializer is registered and locked into a
    ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint=f"{PLUGIN_ID}:GeometryPropagationMaterializer",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical({"requirements": ["numpy>=2.0", "pyarrow>=18.0"]}),
        produces_ir_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        requires_gpu=False,
    )


__all__ = [
    "BUILTIN_METHOD",
    "CONFIG_SCHEMA",
    "DEFAULTS",
    "DEFAULT_FREQUENCY_HZ",
    "MOVING_END_MOBILITY",
    "GeometryPropagationMaterializer",
    "LinkEnd",
    "METHOD_METADATA_KEY",
    "OCCLUSIONS_METADATA_KEY",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "RayOcclusionResult",
    "end_moves",
    "geometry_propagation_manifest",
    "knife_edge_loss_db",
    "link_ends",
    "trace_ray_occlusion",
]
