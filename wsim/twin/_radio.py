"""The link budget the twin's estimates stand on: who transmits, what a path costs, what is heard.

This is an *estimate*, and every service built on it says so. It is not the ``Simulation
Engine``: it has no traffic, no scheduling, no adjudication and no fading. What it does is the
arithmetic of a link — a transmitter's power, less the path loss over a distance, less what the
bodies of a venue cost a wave that must cross them — and it does it for many points at once.

A path is traced through the venue with
:func:`plugins_examples.geometry_propagation.trace_ray_occlusion`, the one ray caster the platform
uses for a venue's geometry. Two things keep a field over a large venue from taking a ray to every
building for every point:

* a body is offered to the caster only when the bounding sphere that holds it meets the path,
  which cannot leave a crossed body out, as the sphere holds all of it;
* a path is traced once, and what it cost is remembered while its two ends, its frequency and the
  venue's geometry stay as they were (:class:`OcclusionCache`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from plugins_examples.geometry_propagation import _body, trace_ray_occlusion
from wsim.contracts import ModelSpecRef, ScenarioSpec, VenueObstacle, sha256_canonical
from wsim.engine_ref.physics import (
    SPEED_OF_LIGHT_MPS,
    log_distance_path_loss_db,
    noise_power_dbm,
)
from wsim.engine_ref.physics import noise_psd_dbm_hz as _noise_psd_dbm_hz
from wsim.engine_ref.primitives import IsotropicAntenna, build_antenna

__all__ = [
    "CONSIDER_MARGIN_DB",
    "LinkBudget",
    "OcclusionCache",
    "Transmitter",
    "bounding_spheres",
    "link_budget",
    "noise_dbm",
    "path_key",
    "path_loss_db",
    "transmitters_of",
]

#: An array of numbers: a column of a field, a row of powers.
Vector = npt.NDArray[np.float64]

#: How far below the strongest un-occluded path a transmitter may lie and still be traced. What a
#: path costs is never less than nothing, so a transmitter this far below the best un-occluded
#: path at a point cannot be the strongest one heard there; it is not traced, and its un-occluded
#: power stands as the estimate of what it contributes.
CONSIDER_MARGIN_DB = 40.0


@dataclass(frozen=True)
class Transmitter:
    """One Radio Interface that transmits, as the link budget sees it."""

    node_id: str
    position_m: tuple[float, float, float]
    tx_power_dbm: float
    center_freq_hz: float
    bandwidth_hz: float
    antenna: ModelSpecRef | None = None
    pointing_az_deg: float = 0.0
    pointing_el_deg: float = 0.0


@dataclass(frozen=True)
class LinkBudget:
    """What each of several points hears from each of several transmitters."""

    received_dbm: Vector
    """``[point][transmitter]``: the power received, in dBm, path loss and occlusion included."""
    occlusion_db: Vector
    """``[point][transmitter]``: what the bodies on the path cost the wave, in dB."""
    occluding: tuple[tuple[tuple[str, ...], ...], ...]
    """``[point][transmitter]``: the bodies on that path, in id order."""
    transmitters: tuple[Transmitter, ...]


@dataclass(frozen=True)
class _Sphere:
    obstacle_id: str
    center: Vector
    radius: float


def transmitters_of(
    scenario: ScenarioSpec | None,
    *,
    online: Callable[[str], bool] | None = None,
    roles: Sequence[str] | None = None,
) -> tuple[Transmitter, ...]:
    """Every Radio Interface that transmits in ``scenario``, node by node in id order.

    ``online`` says whether a node is in service; every node is when it is not given. ``roles``
    names the node roles to take, by their value; every role is taken when it is not given.
    """
    if scenario is None:
        return ()
    taken: list[Transmitter] = []
    for node_id in sorted(scenario.nodes):
        if online is not None and not online(node_id):
            continue
        node = scenario.nodes[node_id]
        profile = scenario.node_profiles.get(node.profile_id)
        if profile is None or (roles is not None and profile.role.value not in roles):
            continue
        for interface in profile.interfaces:
            taken.append(
                Transmitter(
                    node_id=node_id,
                    position_m=(
                        float(node.position_m[0]),
                        float(node.position_m[1]),
                        float(node.position_m[2]),
                    ),
                    tx_power_dbm=float(interface.tx_power_dbm),
                    center_freq_hz=float(interface.band_center_hz),
                    bandwidth_hz=float(interface.bandwidth_hz),
                    antenna=interface.antenna,
                    pointing_az_deg=float(interface.antenna.params.get("pointing_az_deg", 0.0)),
                    pointing_el_deg=float(interface.antenna.params.get("pointing_el_deg", 0.0)),
                )
            )
    return tuple(taken)


def path_loss_db(
    propagation: ModelSpecRef | None, distance_m: npt.ArrayLike, frequency_hz: float
) -> Vector:
    """The large-scale loss over ``distance_m`` by the scenario's propagation model.

    A scenario bound to a materialized channel (``prop.passthrough.v1``) has no distance loss of
    its own, and one whose model the budget cannot evaluate is taken as free space.
    """
    distances = np.asarray(distance_m, dtype=np.float64)
    if propagation is not None and propagation.type in {
        "prop.log_distance.v1",
        "prop.doppler_fast_fading.v1",
    }:
        params = propagation.params
        reference_loss = params.get("reference_loss_db")
        exponent = float(params.get("exponent", params.get("path_loss_exponent", 3.0)))
        return np.asarray(
            log_distance_path_loss_db(
                distances,
                frequency_hz,
                exponent=exponent,
                reference_distance_m=float(params.get("reference_distance_m", 1.0)),
                reference_loss_db=None if reference_loss is None else float(reference_loss),
            ),
            dtype=np.float64,
        )
    if propagation is not None and propagation.type == "prop.passthrough.v1":
        return np.zeros_like(distances, dtype=np.float64)
    return np.asarray(
        20.0
        * np.log10(4.0 * np.pi * np.maximum(distances, 1e-3) * frequency_hz / SPEED_OF_LIGHT_MPS),
        dtype=np.float64,
    )


def noise_dbm(scenario: ScenarioSpec | None, bandwidth_hz: float) -> float:
    """Thermal noise over ``bandwidth_hz``, by the scenario's noise figure and ambient density."""
    environment = scenario.environment if scenario is not None else None
    return noise_power_dbm(
        _noise_psd_dbm_hz(
            -174.0 if environment is None else environment.ambient_psd_dbm_hz,
            5.0 if environment is None else environment.noise_figure_db,
        ),
        bandwidth_hz,
    )


def bounding_spheres(obstacles: Sequence[VenueObstacle]) -> tuple[_Sphere, ...]:
    """A sphere that holds each of ``obstacles``.

    A ``box`` is held by the sphere about its centre of half its space diagonal, however it is
    turned; a ``cylinder`` by the same sphere. A ``polygon`` is held by the sphere about the
    centre of its footprint, from its base to its top.
    """
    spheres: list[_Sphere] = []
    for obstacle in obstacles:
        x, y, z = (float(value) for value in obstacle.position_m)
        sx, sy, sz = (float(value) for value in obstacle.size_m)
        if obstacle.shape == "polygon" and obstacle.footprint_m:
            corners = np.asarray(obstacle.footprint_m, dtype=np.float64)
            middle = corners.mean(axis=0)
            reach = float(np.linalg.norm(corners - middle, axis=1).max())
            spheres.append(
                _Sphere(
                    obstacle.obstacle_id,
                    np.array([middle[0], middle[1], z + sz / 2.0]),
                    math.hypot(reach, sz / 2.0),
                )
            )
        else:
            spheres.append(
                _Sphere(
                    obstacle.obstacle_id,
                    np.array([x, y, z]),
                    0.5 * math.hypot(math.hypot(sx, sy), sz),
                )
            )
    return tuple(spheres)


class OcclusionCache:
    """What a path cost the wave the last time it was traced, kept while its ends stand still.

    A path is named by where it starts, where it ends, its frequency and the venue's geometry.
    Terminals that do not move and stations that stay put give the same path at every estimate, so
    after the first one their cost is read and not traced again. A bounded number of paths is
    kept, and the one used longest ago is the first forgotten.
    """

    def __init__(self, max_entries: int = 200_000) -> None:
        if max_entries < 1:
            raise ValueError("an occlusion cache holds at least one path")
        self._max_entries = max_entries
        self._costs: dict[tuple[Any, ...], tuple[float, tuple[str, ...]]] = {}

    def __len__(self) -> int:
        return len(self._costs)

    def get(self, key: tuple[Any, ...]) -> tuple[float, tuple[str, ...]] | None:
        cost = self._costs.get(key)
        if cost is not None:
            del self._costs[key]  # moved to the end: the most recently used
            self._costs[key] = cost
        return cost

    def put(self, key: tuple[Any, ...], cost: tuple[float, tuple[str, ...]]) -> None:
        self._costs[key] = cost
        while len(self._costs) > self._max_entries:
            del self._costs[next(iter(self._costs))]


def path_key(start: Any, end: Any, frequency_hz: float, geometry: str) -> tuple[Any, ...]:
    """What names a path: its two ends to a millimetre, its frequency, and the venue's geometry."""
    if len(start) == 3 and len(end) == 3:
        return (
            round(float(start[0]), 3),
            round(float(start[1]), 3),
            round(float(start[2]), 3),
            round(float(end[0]), 3),
            round(float(end[1]), 3),
            round(float(end[2]), 3),
            round(float(frequency_hz)),
            geometry,
        )
    return (
        *(round(float(value), 3) for value in start),
        *(round(float(value), 3) for value in end),
        round(float(frequency_hz)),
        geometry,
    )


def _tx_gain_db(transmitter: Transmitter, offsets: Vector) -> Vector:
    """Directional transmit antenna gain in dB along each row of ``offsets``."""
    if transmitter.antenna is None or transmitter.antenna.type == "ant.isotropic.v1":
        return np.zeros(len(offsets), dtype=np.float64)
    try:
        antenna = build_antenna(transmitter.antenna, {})
    except Exception:
        return np.zeros(len(offsets), dtype=np.float64)
    if isinstance(antenna, IsotropicAntenna):
        return np.zeros(len(offsets), dtype=np.float64)
    norms = np.linalg.norm(offsets, axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        directions = np.where(norms > 0.0, offsets / norms, 0.0)
    return np.asarray(
        antenna.gain_db(transmitter.pointing_az_deg, transmitter.pointing_el_deg, directions),
        dtype=np.float64,
    )


def _geometry_digest(obstacles: Sequence[VenueObstacle]) -> str:
    """Content digest of obstacle geometry and attenuation so edits never hit stale cache."""
    if not obstacles:
        return ""
    ordered = sorted(obstacles, key=lambda item: item.obstacle_id)
    return sha256_canonical(
        [
            (
                item.obstacle_id,
                item.shape,
                item.position_m,
                item.size_m,
                item.rotation_deg,
                item.footprint_m,
                item.attenuation_db,
            )
            for item in ordered
        ]
    )[:24]


def link_budget(
    points: npt.ArrayLike,
    transmitters: Sequence[Transmitter],
    *,
    propagation: ModelSpecRef | None,
    obstacles: Sequence[VenueObstacle] = (),
    cache: OcclusionCache | None = None,
    terrain_dem: Any = None,
) -> LinkBudget:
    """What each point hears from each transmitter, over the venue's geometry.

    ``points`` is one position per row. A path from a transmitter to a point costs the large-scale
    loss of its distance and what crossing a body costs the wave — the cheaper of going through
    the bodies on the path and of going around them, as :func:`trace_ray_occlusion` finds it.
    """
    where = np.atleast_2d(np.asarray(points, dtype=np.float64))
    count = len(transmitters)
    received = np.full((len(where), count), -np.inf)
    occlusion = np.zeros((len(where), count))
    occluding: list[list[tuple[str, ...]]] = [[() for _ in range(count)] for _ in range(len(where))]
    if not count or not len(where):
        return LinkBudget(received, occlusion, tuple(map(tuple, occluding)), tuple(transmitters))
    dem_grid = None
    if terrain_dem is not None:
        import contextlib

        from wsim.engine_ref.terrain_dem import DemGrid, sample_elevation_m, terrain_los_loss

        dem_elev = np.asarray(terrain_dem.elevations_m, dtype=np.float64)
        dem_orig = (
            tuple(terrain_dem.origin_xy_m)
            if hasattr(terrain_dem, "origin_xy_m")
            else (float(terrain_dem.origin_x_m), float(terrain_dem.origin_y_m))
        )
        dem_grid = DemGrid(
            elevations_m=dem_elev,
            origin_xy_m=dem_orig,
            step_m=float(terrain_dem.step_m),
            nodata=getattr(terrain_dem, "nodata", None),
        )
        where = where.copy()
        for idx in range(len(where)):
            with contextlib.suppress(ValueError):
                where[idx, 2] += sample_elevation_m(
                    dem_grid, float(where[idx, 0]), float(where[idx, 1])
                )
    iso_columns: list[Vector] = []
    free_columns: list[Vector] = []
    for transmitter in transmitters:
        tx_pos = np.asarray(transmitter.position_m, dtype=np.float64)
        offsets = where - tx_pos
        iso_col = transmitter.tx_power_dbm - path_loss_db(
            propagation,
            np.linalg.norm(offsets, axis=1),
            transmitter.center_freq_hz,
        )
        if dem_grid is not None:
            dem_penalties = np.zeros(len(where), dtype=np.float64)
            for idx in range(len(where)):
                try:
                    dem_penalties[idx] = float(
                        terrain_los_loss(
                            dem_grid, tx_pos, where[idx], transmitter.center_freq_hz
                        ).diffraction_loss_db
                    )
                except ValueError:
                    dem_penalties[idx] = 0.0
            iso_col = iso_col - dem_penalties
        iso_columns.append(iso_col)
        free_columns.append(iso_col + _tx_gain_db(transmitter, offsets))
    iso_free = np.stack(iso_columns, axis=1)
    iso_strongest = iso_free.max(axis=1)
    free = np.stack(free_columns, axis=1)
    spheres = bounding_spheres(obstacles)
    # The caster builds a body's form from the venue's obstacle on every call; built once here,
    # the same form serves every path of the estimate.
    forms = {obstacle.obstacle_id: _body(obstacle) for obstacle in obstacles}
    geometry = _geometry_digest(obstacles)
    centers = np.asarray([sphere.center for sphere in spheres], dtype=np.float64).reshape(-1, 3)
    squared_radii = np.asarray([sphere.radius**2 for sphere in spheres], dtype=np.float64)

    def trace(origin: Vector, rows: Sequence[int], column: int, frequency_hz: float) -> None:
        """Trace each path from ``origin`` to the point of each of ``rows`` on ``column``."""
        if not rows:
            return
        heading = where[list(rows)] - origin
        offset = centers - origin
        squared_length = np.einsum("ij,ij->i", heading, heading)
        dot = heading @ offset.T
        projected = np.clip(
            dot / np.where(squared_length > 0.0, squared_length, 1.0)[:, None],
            0.0,
            1.0,
        )
        # Exact squared distance ||offset - projected * heading||^2 from each obstacle centre to
        # the finite segment [origin, target], valid even when projected is clamped to 0 or 1.
        clearance = (
            np.einsum("ij,ij->i", offset, offset)[None, :]
            - 2.0 * projected * dot
            + (projected * projected) * squared_length[:, None]
        )
        meets = clearance <= squared_radii[None, :] + 1e-9
        for position, row in enumerate(rows):
            near = [
                forms[sphere.obstacle_id]
                for sphere, hit in zip(spheres, meets[position], strict=True)
                if hit
            ]
            if not near:
                continue  # the path meets no body: it costs nothing beyond the distance
            key = path_key(origin, where[row], frequency_hz, geometry)
            cost = cache.get(key) if cache is not None else None
            if cost is None:
                traced = trace_ray_occlusion(origin, where[row], near, frequency_hz=frequency_hz)
                cost = (traced.total_attenuation_db, traced.occluding_obstacle_ids)
                if cache is not None:
                    cache.put(key, cost)
            occlusion[row, column], occluding[row][column] = cost
            received[row, column] = free[row, column] - cost[0]

    for column, transmitter in enumerate(transmitters):
        received[:, column] = free[:, column]
        origin = np.asarray(transmitter.position_m, dtype=np.float64)
        untraced: list[int] = []
        for row in range(len(where)):
            if iso_free[row, column] < iso_strongest[row] - CONSIDER_MARGIN_DB:
                continue  # however clear, it is not the strongest heard here
            if cache is None:
                untraced.append(row)
                continue
            cost = cache.get(path_key(origin, where[row], transmitter.center_freq_hz, geometry))
            if cost is None:
                untraced.append(row)
                continue
            occlusion[row, column], occluding[row][column] = cost
            received[row, column] = free[row, column] - cost[0]
        trace(origin, untraced, column, transmitter.center_freq_hz)
    return LinkBudget(
        received_dbm=received,
        occlusion_db=occlusion,
        occluding=tuple(tuple(row) for row in occluding),
        transmitters=tuple(transmitters),
    )
