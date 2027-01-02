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

Bodies out of reach
-------------------
Testing a body's own shape is work, and a venue may hold hundreds of bodies where a segment
reaches a few. So before it, a *broad phase* sets aside the bodies the segment cannot reach: each
body is held by a box with its walls along the venue's axes, and a segment that misses the box
crosses nothing of the body. The boxes are met by the ray-AABB kernel
(:mod:`wsim.compute.kernels.ray_aabb`), all the segments of a trace at once. The bounds are taken
a little wider than the body, so that no rounding can set aside a body the segment crosses, and
the broad phase decides nothing by itself: what a segment crosses is always what the bodies' own
shapes say.

Determinism: the ray caster is a pure function of the geometry and the frequency. It reads no
clock and draws no random number. The broad phase may run on a device, but as it only sets bodies
aside, the same venue gives the same trace — and the same ``sha256`` — on every host. That is what
lets it stand in for Sionna RT where that is not installed
(:mod:`plugins_examples.sionna_rt_adapter`).
"""

from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import yaml
from pydantic import ValidationError

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.compute.kernels import ray_aabb
from wsim.contracts import (
    CollectedDataAsset,
    DeterministicRng,
    MaterializedIrKind,
    ModelSpecRef,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    TwinVenue,
    VenueObstacle,
    sha256_canonical,
)
from wsim.engine_ref.primitives import MobilityModel, build_mobility
from wsim.engine_ref.terrain_dem import DemGrid, terrain_los_loss
from wsim.gpu_pool.device import NUMPY_BACKEND, ComputeDevice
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
#: NumPy as a compute backend, taken without asking the host for one. One segment is too small a
#: batch to be worth a device, and asking would cost more than the segment's whole broad phase.
_NUMPY = resolve_backend(
    prefer_cuda=False, device_probe=lambda: ComputeDevice(backend=NUMPY_BACKEND, device="cpu")
)
#: The fewest segments and bodies for which the broad phase is worth one call of the ray-AABB
#: kernel. A call costs about what the exact tests of fifteen boxes cost, so a lone segment
#: through a few bodies is tested against each of them as it is, which is the quicker way.
_BROAD_PHASE_FROM_PAIRS = 16
#: The most segments-and-bodies the broad phase judges at one time, so that its arrays stay small
#: whatever a venue holds.
_BROAD_PHASE_PAIRS = 1 << 16
#: How much wider than a body its bounds are taken, as a share of the largest coordinate at play.
#: A body's own test works in the frame of its rotation and the broad phase in the venue's, and
#: the two place a surface differently by a rounding error. A body is never set aside on account
#: of one: the share is ten million times a rounding error, and a billionth of the coordinate.
_BROAD_PHASE_MARGIN = 1e-9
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
        "venue_file": {
            "type": "string",
            "minLength": 1,
            "description": "Optional path to a TwinVenue JSON/YAML file supplying obstacles and"
            " terrain_dem without inlining large obstacle arrays into ScenarioSpec.",
        },
        "terrain_dem": {
            "oneOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["elevations_m", "step_m"],
                    "properties": {
                        "elevations_m": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "array",
                                "minItems": 1,
                                "items": {"type": "number"},
                            },
                        },
                        "origin_xy_m": {
                            "type": "array",
                            "minItems": 2,
                            "maxItems": 2,
                            "items": {"type": "number"},
                        },
                        "origin_x_m": {"type": "number"},
                        "origin_y_m": {"type": "number"},
                        "step_m": {"type": "number", "exclusiveMinimum": 0},
                        "nodata": {"oneOf": [{"type": "null"}, {"type": "number"}]},
                    },
                },
            ],
            "description": (
                "Optional digital elevation model grid added as knife-edge terrain loss."
            ),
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

_MAX_RAY_CACHE_ENTRIES = 65_536
_RAY_CACHE_LOCK = threading.Lock()
_RAY_OCCLUSION_CACHE: OrderedDict[tuple[Any, ...], RayOcclusionResult] = OrderedDict()
_RAY_CACHE_HITS = 0
_RAY_CACHE_MISSES = 0


def clear_ray_cache() -> None:
    """Clear the process-local incremental per-link ray occlusion cache."""
    global _RAY_CACHE_HITS, _RAY_CACHE_MISSES
    with _RAY_CACHE_LOCK:
        _RAY_OCCLUSION_CACHE.clear()
        _RAY_CACHE_HITS = 0
        _RAY_CACHE_MISSES = 0


def ray_cache_stats() -> dict[str, int]:
    """Return ``entries``, ``hits``, and ``misses`` of the per-link ray occlusion cache."""
    with _RAY_CACHE_LOCK:
        return {
            "entries": len(_RAY_OCCLUSION_CACHE),
            "hits": _RAY_CACHE_HITS,
            "misses": _RAY_CACHE_MISSES,
        }


def resolve_venue_params(params: Mapping[str, Any]) -> dict[str, Any]:
    """Expand ``venue_file`` into ``obstacles`` and ``terrain_dem`` when present."""
    resolved = dict(params)
    venue_file = resolved.get("venue_file")
    if venue_file is None:
        return resolved
    path = Path(str(venue_file))
    if not path.is_file():
        raise SchemaValidationError(
            f"venue_file {str(venue_file)!r} does not exist",
            details={"reason": "venue_file_not_found", "venue_file": str(venue_file)},
        )
    try:
        raw_text = path.read_text(encoding="utf-8")
        doc = (
            json.loads(raw_text) if raw_text.lstrip().startswith("{") else yaml.safe_load(raw_text)
        )
        venue = TwinVenue.model_validate(doc)
    except Exception as exc:
        raise SchemaValidationError(
            f"venue_file {str(venue_file)!r} is not a valid TwinVenue: {exc}",
            details={"reason": "invalid_venue_file", "venue_file": str(venue_file)},
        ) from exc
    if "obstacles" not in resolved:
        resolved["obstacles"] = [obs.model_dump(mode="json") for obs in venue.obstacles]
    if "terrain_dem" not in resolved and venue.terrain_dem is not None:
        resolved["terrain_dem"] = venue.terrain_dem.model_dump(mode="json")
    return resolved


def _dem_grid_of(raw_dem: Any) -> DemGrid | None:
    if raw_dem is None:
        return None
    if not isinstance(raw_dem, Mapping):
        raise SchemaValidationError(
            "terrain_dem must be a mapping holding elevations_m and step_m",
            details={"parameter": "terrain_dem"},
        )
    try:
        elev: Any = raw_dem.get("elevations_m")
        orig: Any = raw_dem.get("origin_xy_m")
        if orig is None:
            orig = (float(raw_dem.get("origin_x_m", 0.0)), float(raw_dem.get("origin_y_m", 0.0)))
        step: Any = raw_dem.get("step_m")
        nodata: Any = raw_dem.get("nodata")
        return DemGrid(
            elevations_m=elev,
            origin_xy_m=orig,
            step_m=step,
            nodata=nodata,
        )
    except (TypeError, ValueError) as exc:
        raise SchemaValidationError(
            f"terrain_dem is invalid: {exc}",
            details={"parameter": "terrain_dem"},
        ) from exc


def _bodies_digest(bodies: Sequence[_Body]) -> str:
    if not bodies:
        return "empty"
    return sha256_canonical(
        [
            [
                b.obstacle_id,
                b.shape,
                [float(v) for v in b.centre.tolist()],
                [float(v) for v in b.half.tolist()],
                [float(b.z_low), float(b.z_high)],
                [float(v) for v in b.inverse_rotation.ravel().tolist()],
                b.attenuation_db,
                None if b.footprint is None else b.footprint.tolist(),
            ]
            for b in bodies
        ]
    )[:24]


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
    backend: ComputeBackend | None = None,
) -> RayOcclusionResult:
    """Trace the segment from ``p0`` to ``p1`` through ``obstacles``.

    ``obstacles`` are the venue's own ``VenueObstacle`` objects, or the same as mappings. The
    diffraction loss is that of a wave at ``frequency_hz``.

    ``backend`` is the compute backend of the broad phase, the call of the ray-AABB kernel that
    sets aside the bodies the segment cannot reach. Left unset, NumPy computes it: one segment is
    too small a batch to be worth moving to a device, and the host is not asked what it has. The
    result is the same on every compute backend, as the broad phase only sets bodies aside.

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
    may_cross = _may_cross(
        start[None, :], end[None, :], bodies, _NUMPY if backend is None else backend
    )
    return _occlusion(
        start,
        end - start,
        bodies,
        may_cross[0],
        frequency_hz=frequency_hz,
        diffraction=diffraction,
    )


def _may_cross(
    starts: npt.NDArray[np.float64],
    ends: npt.NDArray[np.float64],
    bodies: Sequence[_Body],
    backend: ComputeBackend | None,
) -> npt.NDArray[np.bool_]:
    """Which bodies each segment may cross: ``True`` wherever nothing sets the body aside.

    ``starts[r]`` and ``ends[r]`` are the ends of segment ``r``, and the result is ``(R, B)`` for
    ``B`` bodies. A segment that misses the bounds of a body, widened by ``_BROAD_PHASE_MARGIN``,
    crosses nothing of the body, and the caster does not test the body's shape for it. This is the
    broad phase, and it is the ray-AABB kernel that computes it, on ``backend``: the host's compute
    backend where none is given, asked for only where there is enough to judge.

    Where there is less to judge than one call of the kernel costs, nothing is set aside. Nor is
    anything where the numbers are too large to take a difference of without overflowing: there
    the broad phase could not be trusted to set nothing aside that is crossed.
    """
    crossed = np.ones((len(starts), len(bodies)), dtype=np.bool_)
    if len(starts) * len(bodies) < _BROAD_PHASE_FROM_PAIRS:
        return crossed
    lower = np.array([body.min_m for body in bodies], dtype=np.float64)
    upper = np.array([body.max_m for body in bodies], dtype=np.float64)
    reach = max(float(np.abs(values).max()) for values in (starts, ends, lower, upper))
    if not math.isfinite(2.0 * reach):  # neither where a number is NaN or infinite
        return crossed
    margin = _BROAD_PHASE_MARGIN * reach
    return ray_aabb.intersect_rays_aabbs(
        starts,
        ends,
        ray_aabb.AabbArrays(lower - margin, upper + margin),
        chunk_size=max(1, _BROAD_PHASE_PAIRS // len(bodies)),
        backend=resolve_backend() if backend is None else backend,
    ).hit


def _occlusion(
    start: npt.NDArray[np.float64],
    heading: npt.NDArray[np.float64],
    bodies: Sequence[_Body],
    may_cross: npt.NDArray[np.bool_],
    *,
    frequency_hz: float,
    diffraction: bool,
) -> RayOcclusionResult:
    """What the segment from ``start`` along ``heading`` meets, among the bodies it may cross, and
    what meeting them costs the wave. The bodies are taken in the order given."""
    crossed = [
        (body, span)
        for body, reachable in zip(bodies, may_cross, strict=True)
        if reachable and (span := body.crossing(start, heading)) is not None
    ]
    if not crossed:
        return RayOcclusionResult(False, (), 0.0)
    penetration = sum(body.attenuation_db for body, _ in crossed)
    wavelength_m = _SPEED_OF_LIGHT_MPS / frequency_hz
    length = float(np.linalg.norm(heading))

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


def _rays(
    link: Mapping[str, Any], times: Sequence[float]
) -> list[tuple[float, npt.NDArray[np.float64], npt.NDArray[np.float64]]]:
    """Where ``link`` is cast: the sample time, and where its two ends stand then.

    A link whose ends stand still is cast once, and its loss is every sample's: its one ray is that
    of the first sample time. A link an end of which moves is cast again at each sample time,
    between the places the ends hold at that instant.
    """
    source, destination = link_ends(link)
    if not end_moves(link):
        return [(times[0], source.position_m, destination.position_m)] if times else []
    return [
        (
            value,
            _point(source.where_at(value), "src_position_m"),
            _point(destination.where_at(value), "dst_position_m"),
        )
        for value in times
    ]


def _cast(
    rays: Sequence[tuple[float, npt.NDArray[np.float64], npt.NDArray[np.float64]]],
    bodies: Sequence[_Body],
    may_cross: npt.NDArray[np.bool_],
    *,
    frequency_hz: float,
    diffraction: bool,
) -> list[tuple[float, float, RayOcclusionResult]]:
    """``(sim_time_s, distance_m, what the ray met)`` for each ray of ``rays``.

    ``may_cross`` gives, one row a ray, which bodies the ray may cross, as the broad phase says.
    """
    return [
        (
            value,
            float(np.linalg.norm(end - start)),
            _occlusion(
                start,
                end - start,
                bodies,
                reachable,
                frequency_hz=frequency_hz,
                diffraction=diffraction,
            ),
        )
        for (value, start, end), reachable in zip(rays, may_cross, strict=True)
    ]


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
    """One obstacle of a venue, in the frame its own rotation gives it.

    ``min_m`` and ``max_m`` are the corners of the least box, with its walls along the venue's
    axes, that holds the whole body: the bounds the broad phase sets a segment against.
    """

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
    min_m: npt.NDArray[np.float64]
    max_m: npt.NDArray[np.float64]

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
            # The footprint is in the venue's own plane, so its reach is the body's.
            assert footprint is not None  # a polygon has its footprint, as the contract holds
            lower = np.array([footprint[:, 0].min(), footprint[:, 1].min(), low])
            upper = np.array([footprint[:, 0].max(), footprint[:, 1].max(), high])
        else:
            low, high = float(centre[2] - half[2]), float(centre[2] + half[2])
            reach = np.abs(turn[2]) @ half  # how far the turned body reaches above its centre
            # How far the turned body reaches from its centre on each axis of the venue.
            spread = np.abs(turn) @ half
            if obstacle.shape == "cylinder":
                radius = float(min(half[0], half[1]))
                reach = abs(float(turn[2, 2])) * float(half[2]) + radius * math.hypot(
                    float(turn[2, 0]), float(turn[2, 1])
                )
                # The axis of the cylinder reaches ``half[2]`` along the turn's third column, and
                # its disc of ``radius`` reaches along a unit vector of the other two columns.
                spread = np.abs(turn[:, 2]) * half[2] + radius * np.hypot(turn[:, 0], turn[:, 1])
            top = float(centre[2] + reach)
            lower, upper = centre - spread, centre + spread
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
            min_m=lower,
            max_m=upper,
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
        """Materialize ``params`` and stamp ``metadata`` into the file beside the method's name.

        The broad phase of the trace, which judges every ray against every body in one call, runs
        on the host's compute backend.
        """
        global _RAY_CACHE_HITS, _RAY_CACHE_MISSES
        params = resolve_venue_params(params)
        options = {**DEFAULTS, **params}
        frequency_hz = _frequency(params["frequency_hz"])
        # A body named twice is one body, and is crossed once, as for a lone ray.
        bodies = list(
            {body.obstacle_id: body for body in map(_body, options["obstacles"])}.values()
        )
        dem_grid = _dem_grid_of(options.get("terrain_dem"))
        geom_digest = _bodies_digest(bodies)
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
        rays = [_rays(link, times) for link in params["links"]]
        may_cross = _may_cross(
            np.array([start for link_rays in rays for _, start, _ in link_rays]).reshape(-1, 3),
            np.array([end for link_rays in rays for _, _, end in link_rays]).reshape(-1, 3),
            bodies,
            None,
        )
        schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
        columns: dict[str, list[Any]] = {name: [] for name in schema.names}
        occluded: dict[str, dict[str, Any]] = {}
        first = 0
        for link, link_rays in zip(params["links"], rays, strict=True):
            may_reach = may_cross[first : first + len(link_rays)]
            first += len(link_rays)
            found: list[tuple[float, float, RayOcclusionResult]] = []
            uncached_indices: list[int] = []
            uncached_rays: list[tuple[float, npt.NDArray[np.float64], npt.NDArray[np.float64]]] = []
            cached_results: dict[int, tuple[float, float, RayOcclusionResult]] = {}
            for r_idx, (t_val, r_start, r_end) in enumerate(link_rays):
                dist_m = float(np.linalg.norm(r_end - r_start))
                if not bodies or not bool(np.any(may_reach[r_idx])):
                    cached_results[r_idx] = (
                        t_val,
                        dist_m,
                        RayOcclusionResult(False, (), 0.0),
                    )
                    continue
                cache_key = (
                    geom_digest,
                    round(float(r_start[0]), 6),
                    round(float(r_start[1]), 6),
                    round(float(r_start[2]), 6),
                    round(float(r_end[0]), 6),
                    round(float(r_end[1]), 6),
                    round(float(r_end[2]), 6),
                    frequency_hz,
                    diffraction,
                )
                with _RAY_CACHE_LOCK:
                    hit = _RAY_OCCLUSION_CACHE.get(cache_key)
                    if hit is not None:
                        _RAY_OCCLUSION_CACHE.move_to_end(cache_key)
                        _RAY_CACHE_HITS += 1
                if hit is not None:
                    cached_results[r_idx] = (t_val, dist_m, hit)
                else:
                    uncached_indices.append(r_idx)
                    uncached_rays.append((t_val, r_start, r_end))
            if uncached_rays:
                sub_reach = may_reach[np.asarray(uncached_indices, dtype=np.intp)]
                cast_sub = _cast(
                    uncached_rays,
                    bodies,
                    sub_reach,
                    frequency_hz=frequency_hz,
                    diffraction=diffraction,
                )
                with _RAY_CACHE_LOCK:
                    for r_idx, (t_val, r_start, r_end), (_, dist_m, res) in zip(
                        uncached_indices, uncached_rays, cast_sub, strict=True
                    ):
                        cache_key = (
                            geom_digest,
                            round(float(r_start[0]), 6),
                            round(float(r_start[1]), 6),
                            round(float(r_start[2]), 6),
                            round(float(r_end[0]), 6),
                            round(float(r_end[1]), 6),
                            round(float(r_end[2]), 6),
                            frequency_hz,
                            diffraction,
                        )
                        _RAY_OCCLUSION_CACHE[cache_key] = res
                        _RAY_CACHE_MISSES += 1
                        while len(_RAY_OCCLUSION_CACHE) > _MAX_RAY_CACHE_ENTRIES:
                            _RAY_OCCLUSION_CACHE.popitem(last=False)
                        cached_results[r_idx] = (t_val, dist_m, res)
            found = [cached_results[i] for i in range(len(link_rays))]
            if found and not end_moves(link):
                # A link whose ends stand still is cast once, and its loss is every sample's.
                _, distance_m, result = found[0]
                found = [(value, distance_m, result) for value in times]
            ray_lookup = {t_val: (r_start, r_end) for t_val, r_start, r_end in link_rays}
            default_endpoints = link_rays[0][1], link_rays[0][2]
            for value, distance_m, result in found:
                base_db = _base_loss_db(
                    max(distance_m, float(options["reference_distance_m"])), options
                )
                dem_loss_db = 0.0
                if dem_grid is not None:
                    ep_start, ep_end = ray_lookup.get(value, default_endpoints)
                    try:
                        dem_loss_db = float(
                            terrain_los_loss(
                                dem_grid, ep_start, ep_end, frequency_hz
                            ).diffraction_loss_db
                        )
                    except ValueError:
                        dem_loss_db = 0.0
                columns["src_node_id"].append(str(link["src_node_id"]))
                columns["src_interface_id"].append(str(link.get("src_interface_id", "")))
                columns["dst_node_id"].append(str(link["dst_node_id"]))
                columns["dst_interface_id"].append(str(link.get("dst_interface_id", "")))
                columns["sim_time_s"].append(value)
                columns["path_loss_db"].append(base_db + result.total_attenuation_db + dem_loss_db)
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
    "clear_ray_cache",
    "end_moves",
    "geometry_propagation_manifest",
    "knife_edge_loss_db",
    "link_ends",
    "ray_cache_stats",
    "resolve_venue_params",
    "trace_ray_occlusion",
]
