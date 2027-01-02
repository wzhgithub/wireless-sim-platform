"""``MaterializedPlugin``: Sionna RT where it is installed, the built-in ray caster everywhere else.

Where the buildings of a venue are to block radio waves, a trace is computed by tracing rays
through the venue's geometry. ``Sionna RT`` does this with a real ray tracer, on a host that has a
GPU or, through Dr.Jit's LLVM back end, a processor; it is an optional dependency
(``uv sync --extra sionna``) and never one of the core (ADR-0013). :class:`SionnaRtMaterializer`
is the one binding to name for a trace: it delegates the tracing to Sionna RT when that is
installed and switched on, and otherwise falls back on the built-in 3D geometric ray caster
(:mod:`plugins_examples.geometry_propagation`).

The fallback is exact, and it says so. It writes, byte for byte, what the built-in caster writes
for the same parameters. The trace's file metadata names the built-in caster as the method and
gives the reason for the fallback under ``wsim.sionna_rt_fallback_reason``::

    sionna_rt_not_installed   Sionna RT is not installed on this host.
    sionna_rt_disabled        The invocation switched it off (``use_sionna_rt`` false).
    sionna_rt_error: ...      Sionna RT is installed but could not trace: its back end cannot
                              start on this host, a body is made of a material it does not know,
                              or it raised something else. Nothing it worked out is kept.
    sionna_rt_no_path: ...    Sionna RT found no path for a link of the scene. A trace holds
                              finite losses only, and none is invented for a link without one.

Both write a ``CHANNEL_TRACE_TENSOR`` of one form, so one scenario compiles and runs the same way
on a laptop and on a GPU server, and a field or a coverage grid says which of the two produced it.
A link an end of which moves is traced at every sample time from where its ends stand then, on
both paths, by the mobility the link names for that end
(:class:`~plugins_examples.geometry_propagation.LinkEnd`).

The Sionna RT path speaks the interface of sionna-rt 2.2.1. The scene is an empty
``sionna.rt.Scene`` at the trace's frequency, holding every body of the venue: a closed mesh over
the geometry of :func:`mesh_geometry` — a Mitsuba mesh, which is what Sionna RT builds its scene
objects from — carrying the ITU-R P.2040 radio material the body names in
``VenueObstacle.material``.
The bodies are built once for a trace, however many sample times it has. A body named twice is one
body, as it is for the built-in caster. A body whose material Sionna RT does not know stops the
path, and nothing is put in its place: the trace falls back and names the body.

The radios in the scene are those of one sample time: every distinct position a link starts from
at that time is a transmitter and every one a link ends at is a receiver, each with one isotropic
antenna. At the next sample time they give way to that time's, so the path solver is never asked
for the channels between the places of one sample time and those of another. A sample time at
which every link stands where it stood at an earlier one is not solved again.

The paths are found by ``sionna.rt.PathSolver``, in its deterministic mode and with one seed, so a
scene gives the same trace on every run. What a path may do is named by the parameters:
``sionna_max_depth`` is the most interactions with the scene a path may have,
``sionna_reflection`` lets it mirror off surfaces and ``sionna_diffraction`` lets it bend around
their edges. A path also starts from the line of sight and may pass through a surface, as Sionna
RT's own defaults have it: that is what crossing a body costs there, by the material it is made of.
No path is scattered. A closed body has two surfaces on the way through, so under the default
depth of one no path passes through a body; and a wave bends around only one edge of a body at a
time, which clears the body only when one of the two ends stands high enough. A link for which no
path is left has no loss, and the trace falls back.

Determinism: the built-in caster is a pure function of the geometry. Sionna RT repeats a trace for
a fixed scene and release when its solver is deterministic, which is asked of it here; the solver's
default mode does not promise that. Which of the two runs is decided by the host and the parameters
alone, and the content-addressed cache keeps their traces apart by the hardware profile tag.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

from plugins_examples.geometry_propagation import (
    CONFIG_SCHEMA as _GEOMETRY_SCHEMA,
)
from plugins_examples.geometry_propagation import (
    DEFAULTS,
    METHOD_METADATA_KEY,
    GeometryPropagationMaterializer,
    link_ends,
    resolve_venue_params,
    write_trace_with_metadata,
)
from wsim.compute.arbiter import acquire_host_gpu_lease
from wsim.compute.backend import release_cuda_cache
from wsim.contracts import (
    CollectedDataAsset,
    DeterministicRng,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    VenueObstacle,
    sha256_canonical,
)
from wsim.materializer import IR_SCHEMA_VERSION, ir_arrow_schema

#: ``plugin_id`` of the adapter, for the manifest and the plugin registry.
PLUGIN_ID = "plugins_examples.sionna_rt_channel"
#: The version of the manifest: this tracer's own, as the built-in ray caster's — its schema is
#: this adapter's, and it changed with it (see ``plugins_examples.geometry_propagation``).
PLUGIN_VERSION = "1.1.0"
#: What a trace's file metadata says computed it, when Sionna RT did.
SIONNA_METHOD = "sionna_rt"
#: File-metadata key giving, in a trace the built-in caster wrote for this adapter, why Sionna RT
#: did not.
FALLBACK_REASON_KEY = "wsim.sionna_rt_fallback_reason"
NOT_INSTALLED = "sionna_rt_not_installed"
DISABLED = "sionna_rt_disabled"
ERROR = "sionna_rt_error"
NO_PATH = "sionna_rt_no_path"

#: The seed Sionna RT draws its candidate paths from. One scene is one trace only because the
#: solver is asked for its deterministic mode; the seed alone does not make it so.
SIONNA_SEED = 42


class SionnaNoPath(Exception):
    """Sionna RT found no path for a link of the scene, so it gives no loss for that link."""


DEFAULTS = {
    **DEFAULTS,
    "use_sionna_rt": True,
    "sionna_max_depth": 1,
    "sionna_reflection": False,
    "sionna_diffraction": True,
}

CONFIG_SCHEMA: dict[str, Any] = {
    **_GEOMETRY_SCHEMA,
    "properties": {
        **_GEOMETRY_SCHEMA["properties"],
        "use_sionna_rt": {
            "type": "boolean",
            "description": "false traces with the built-in ray caster even where Sionna RT is"
            " installed.",
        },
        "sionna_max_depth": {
            "type": "integer",
            "minimum": 0,
            "description": "How many interactions with the scene a path may have under Sionna RT.",
        },
        "sionna_reflection": {"type": "boolean"},
        "sionna_diffraction": {"type": "boolean"},
    },
}

#: What Sionna RT may raise when it is installed but cannot serve: each of these falls back.
_SIONNA_FAILURES = (
    ImportError,
    AttributeError,
    KeyError,
    IndexError,
    TypeError,
    ValueError,
    RuntimeError,
    OSError,
)


def is_sionna_rt_available() -> bool:
    """Whether ``sionna.rt`` can be imported on this host, without importing it.

    The probe looks for the module where the ``sionna`` package is; it does not load Sionna RT,
    which brings up a GPU framework.
    """
    if sys.modules.get("sionna.rt") is not None:
        return True
    try:
        package = importlib.util.find_spec("sionna")
    except (ImportError, ValueError):
        return False
    if package is None or not package.submodule_search_locations:
        return False
    try:
        found = importlib.machinery.PathFinder.find_spec(
            "sionna.rt", list(package.submodule_search_locations)
        )
    except (ImportError, ValueError):
        return False
    return found is not None


class SionnaRtMaterializer:
    """``materialize(params, upstream_assets, rng, out_dir) -> (kind, path, schema version)``.

    Takes the parameters of
    :class:`~plugins_examples.geometry_propagation.GeometryPropagationMaterializer`.
    With Sionna RT installed and ``use_sionna_rt`` true, the venue's obstacles, transmitters and
    receivers are put into a Sionna RT scene and the channel of every link is read from the paths
    Sionna RT finds. Otherwise the built-in ray caster traces the same parameters.
    """

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        del upstream_assets, rng  # no random number is drawn on either path
        params = resolve_venue_params(params)
        if not params.get("use_sionna_rt", DEFAULTS["use_sionna_rt"]):
            return self._fallback(params, out_dir, DISABLED)
        if not is_sionna_rt_available():
            return self._fallback(params, out_dir, NOT_INSTALLED)
        try:
            rt = importlib.import_module("sionna.rt")
            with acquire_host_gpu_lease(vram_bytes=2 * 1024 * 1024 * 1024, active=True):
                losses = _trace_with_sionna(rt, params)
        except SionnaNoPath as failure:
            return self._fallback(params, out_dir, f"{NO_PATH}: {failure}")
        except _SIONNA_FAILURES as failure:
            if "memory" in str(failure).lower():
                release_cuda_cache()
            return self._fallback(params, out_dir, f"{ERROR}: {type(failure).__name__}: {failure}")
        return _write_sionna_trace(params, losses, out_dir)

    def _fallback(
        self, params: dict[str, Any], out_dir: Path, reason: str
    ) -> tuple[MaterializedIrKind, Path, str]:
        """Trace with the built-in ray caster and say in the file why Sionna RT was not used."""
        return GeometryPropagationMaterializer().materialize_into(
            params, out_dir, **{FALLBACK_REASON_KEY: reason}
        )


def _trace_with_sionna(rt: Any, params: dict[str, Any]) -> list[list[float]]:
    """The path loss in dB of every link at every sample time, as Sionna RT finds it for the scene
    of the parameters.

    ``rt`` is the ``sionna.rt`` package, which has chosen the back end it runs on when it was
    imported: a GPU where there is one, Dr.Jit's LLVM back end otherwise. Nothing here sets it.

    The venue's bodies are built once and stay in the scene. The radios are those of one sample
    time at a time: a link an end of which moves stands in the scene at the place that end holds at
    that instant, a transmitter and a receiver for each, each once where two coincide. The path
    solver is called once for every sample time at which any link stands somewhere it has not
    stood yet, and for no sample time twice. A scene of links that stand still is therefore solved
    once for the whole trace, and a scene where they move is solved once at each sample time with
    the places of that time alone: the cost grows with the sample times, not with their square.
    """
    options = {**DEFAULTS, **params}
    depth = int(options["sionna_max_depth"])
    times = [float(value) for value in params["sample_times_s"]]
    links = params["links"]
    places = [
        [(source.where_at(time), destination.where_at(time)) for time in times]
        for source, destination in map(link_ends, links)
    ]
    array = rt.PlanarArray(
        num_rows=1,
        num_cols=1,
        vertical_spacing=0.5,
        horizontal_spacing=0.5,
        pattern="iso",
        polarization="V",
    )
    objects = _scene_objects(rt, importlib.import_module("mitsuba"), options["obstacles"])
    frequency_hz = float(params["frequency_hz"])

    def scene_of_the_venue() -> Any:
        """An empty scene at the trace's frequency, with the venue's bodies in it."""
        scene = rt.Scene()
        scene.frequency = frequency_hz
        scene.tx_array = array
        scene.rx_array = array
        scene.add(objects)
        return scene

    solver = rt.PathSolver(deterministic=True)
    # What the scene holds at each sample time, and the key that tells two such scenes apart.
    snapshots = [tuple(link_places[index] for link_places in places) for index in range(len(times))]
    moments = [
        tuple((_key(source), _key(receiver)) for source, receiver in snapshot)
        for snapshot in snapshots
    ]
    scene = scene_of_the_venue()
    shown: list[str] = []  # the names of the radios the scene holds
    losses: list[list[float]] = [[] for _ in links]
    solved: dict[tuple[Any, ...], list[float]] = {}
    for snapshot, moment in zip(snapshots, moments, strict=True):
        if moment not in solved:
            sources = _distinct(source for source, _ in snapshot)
            receivers = _distinct(receiver for _, receiver in snapshot)
            # The radios of the sample time before give way to those of this one: taken out by
            # name where the scene can remove an object, or left behind in a scene made anew.
            if shown and callable(getattr(scene, "remove", None)):
                for name in shown:
                    scene.remove(name)
            elif shown:
                scene = scene_of_the_venue()
            scene.add(
                [
                    rt.Transmitter(name=f"tx-{number}", position=_place(position))
                    for number, position in enumerate(sources)
                ]
            )
            scene.add(
                [
                    rt.Receiver(name=f"rx-{number}", position=_place(position))
                    for number, position in enumerate(receivers)
                ]
            )
            shown = [f"tx-{number}" for number in range(len(sources))]
            shown += [f"rx-{number}" for number in range(len(receivers))]
            paths = solver(
                scene,
                max_depth=depth,
                los=True,
                specular_reflection=bool(options["sionna_reflection"]),
                diffuse_reflection=False,
                refraction=True,
                diffraction=bool(options["sionna_diffraction"]),
                seed=SIONNA_SEED,
            )
            coefficients, _ = paths.cir(normalize_delays=True, out_type="numpy")
            # Sionna RT works in single precision; the powers of a link are summed in double.
            solved[moment] = [
                found[0]
                for found in _path_losses_db(
                    np.asarray(coefficients, dtype=np.complex128),
                    sources,
                    receivers,
                    links,
                    [[pair] for pair in snapshot],
                    depth,
                )
            ]
        for link, found in enumerate(solved[moment]):
            losses[link].append(found)
    return losses


def _place(position: Any) -> list[float]:
    """A position of the venue as the three numbers a radio device of Sionna RT takes."""
    return [float(value) for value in position]


def _scene_objects(rt: Any, mitsuba: Any, obstacles: Sequence[Any]) -> list[Any]:
    """The venue's bodies as scene objects of Sionna RT: closed meshes, each of its material.

    A mesh is built the way Mitsuba builds one, from its vertex positions and its faces, and
    carries a radio material of ITU-R P.2040. The bodies of one material share that material, as
    the scenes of Sionna RT share theirs.
    """
    materials: dict[str, Any] = {}
    objects: list[Any] = []
    for index, body in enumerate(_bodies(obstacles)):
        vertices, faces = mesh_geometry(body)
        mesh = mitsuba.Mesh(
            name=f"obstacle-{index}",
            vertex_count=len(vertices),
            face_count=len(faces),
            has_vertex_normals=False,
            has_vertex_texcoords=False,
        )
        parameters = mitsuba.traverse(mesh)
        parameters["vertex_positions"] = np.asarray(vertices, dtype=np.float32).reshape(-1)
        parameters["faces"] = np.asarray(faces, dtype=np.uint32).reshape(-1)
        parameters.update()
        if body.material not in materials:
            materials[body.material] = _radio_material(rt, body)
        objects.append(
            rt.SceneObject(
                mi_mesh=mesh, name=f"obstacle-{index}", radio_material=materials[body.material]
            )
        )
    return objects


def _bodies(obstacles: Sequence[Any]) -> list[VenueObstacle]:
    """The venue's bodies, each once: a body named twice is one body, as for the built-in caster.

    Two meshes in one place would be traced as two walls.
    """
    validated = [_body(obstacle) for obstacle in obstacles]
    return list({body.obstacle_id: body for body in validated}.values())


def _body(obstacle: Any) -> VenueObstacle:
    """The obstacle as the contract holds it; a body that is no ``VenueObstacle`` is refused."""
    try:
        model = (
            obstacle
            if isinstance(obstacle, VenueObstacle)
            else VenueObstacle.model_validate(obstacle)
        )
    except ValueError as error:
        raise SchemaValidationError(
            f"an obstacle of the venue is not a VenueObstacle: {error}",
            details={"reason": "invalid_obstacle"},
        ) from error
    return model


def _radio_material(rt: Any, body: VenueObstacle) -> Any:
    """The ITU-R P.2040 material a body is made of, as Sionna RT's radio material.

    Sionna RT knows a fixed set of materials by name. One it does not know is not replaced by
    another: the error names the body, and the caller falls back on the built-in caster.
    """
    try:
        return rt.ITURadioMaterial(name=f"mat-{body.material}", itu_type=body.material)
    except ValueError as error:
        raise ValueError(
            f"the body '{body.obstacle_id}' is made of '{body.material}', which is not a material"
            f" of ITU-R P.2040 that Sionna RT knows ({error})"
        ) from error


def _path_losses_db(
    coefficients: npt.NDArray[np.complex128],
    sources: list[npt.NDArray[np.float64]],
    receivers: list[npt.NDArray[np.float64]],
    links: Sequence[Mapping[str, Any]],
    places: Sequence[Sequence[tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]]],
    depth: int,
) -> list[list[float]]:
    """The path loss in dB of every link at every sample time, from the channel coefficients
    Sionna RT returned.

    ``places`` gives, for each link of ``links``, where its source and its receiver stand at each
    sample time. The coefficients have six axes, in this order: receiver, receiver antenna,
    transmitter, transmitter antenna, path and time step. A link's channel at a sample time is the
    sum of its paths' powers, over the one antenna at each end and at the first instant; its loss
    is ten times the logarithm of that power. Sionna RT scales a line-of-sight path ``d`` metres
    long to ``(lambda / 4 pi d)^2``, so this is the whole path loss, spreading included.
    """
    if coefficients.ndim != 6:
        raise ValueError(
            f"Sionna RT returned channel coefficients with {coefficients.ndim} axes, not 6"
            " (receiver, receiver antenna, transmitter, transmitter antenna, path, time step)"
        )
    power = (np.abs(coefficients) ** 2).sum(axis=4)
    power = _one_element(power, 1, "receiver antennas")
    power = _one_element(power, 2, "transmitter antennas")
    power = _one_element(power, 2, "time steps")
    if power.shape != (len(receivers), len(sources)):
        raise ValueError(
            f"Sionna RT returned channels for {power.shape[0]} receivers and {power.shape[1]}"
            f" transmitters, not {len(receivers)} and {len(sources)}"
        )
    where_source, where_receiver = _position_index(sources), _position_index(receivers)
    losses: list[list[float]] = []
    for link, link_places in zip(links, places, strict=True):
        losses.append(
            [
                _channel_loss_db(
                    power,
                    where_source[_key(source)],
                    where_receiver[_key(receiver)],
                    link,
                    depth,
                )
                for source, receiver in link_places
            ]
        )
    return losses


def _channel_loss_db(
    power: npt.NDArray[np.float64], source: int, receiver: int, link: Mapping[str, Any], depth: int
) -> float:
    """The loss in dB of the channel from transmitter ``source`` to receiver ``receiver``."""
    received = float(power[receiver, source])
    if not received > 0.0:
        # No path carries no power, and a trace holds finite losses only. Nothing is invented
        # for such a link: the caller traces the whole scene with the built-in caster instead.
        raise SionnaNoPath(
            f"Sionna RT found no path from {link['src_node_id']} to {link['dst_node_id']}"
            f" with sionna_max_depth {depth}"
        )
    return -10.0 * math.log10(received)


def _one_element(values: npt.NDArray[np.float64], axis: int, what: str) -> npt.NDArray[np.float64]:
    """Drop axis ``axis`` of a link's power, which holds the one antenna or the one instant the
    scene was asked for."""
    if values.shape[axis] != 1:
        raise ValueError(f"Sionna RT returned {values.shape[axis]} {what}, not one")
    return values.reshape(tuple(size for index, size in enumerate(values.shape) if index != axis))


#: A position as it is told from another: its three numbers, which are equal exactly where the two
#: positions are, a negative zero being the same number as a positive one.
_Place = tuple[float, float, float]


def _key(position: Any) -> _Place:
    """The key of a position, as :data:`_Place` describes."""
    x, y, z = (float(value) for value in position)
    return (x, y, z)


def _distinct(positions: Any) -> list[npt.NDArray[np.float64]]:
    """The positions among ``positions``, each once, in the order they first come."""
    seen: dict[_Place, npt.NDArray[np.float64]] = {}
    for position in positions:
        seen.setdefault(_key(position), np.asarray(position, dtype=np.float64))
    return list(seen.values())


def _position_index(
    positions: Sequence[npt.NDArray[np.float64]],
) -> dict[_Place, int]:
    """Where each of ``positions`` stands among them, to be read in one step. ``positions`` holds
    each place once, as :func:`_distinct` gives them."""
    return {_key(position): index for index, position in enumerate(positions)}


def mesh_geometry(obstacle: VenueObstacle) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.int64]]:
    """A closed triangular mesh of a ``VenueObstacle``, in venue coordinates.

    A box is twelve triangles, a cylinder a prism of many sides, and a polygon the extrusion of
    its footprint. Used to hand the venue's bodies to Sionna RT.
    """
    centre = np.asarray(obstacle.position_m, dtype=np.float64)
    size = np.asarray(obstacle.size_m, dtype=np.float64)
    if obstacle.shape == "polygon":
        assert obstacle.footprint_m is not None
        outline = np.asarray(obstacle.footprint_m, dtype=np.float64)
        return _extruded(outline, float(centre[2]), float(centre[2] + size[2]))
    turn = _rotation(obstacle.rotation_deg)
    if obstacle.shape == "cylinder":
        radius = float(min(size[0], size[1])) / 2.0
        outline = np.asarray(
            [
                (
                    radius * math.cos(2.0 * math.pi * index / 24),
                    radius * math.sin(2.0 * math.pi * index / 24),
                )
                for index in range(24)
            ]
        )
        vertices, faces = _extruded(outline, -size[2] / 2.0, size[2] / 2.0)
    else:
        corners = np.asarray(
            [
                (x, y, z)
                for z in (-size[2] / 2.0, size[2] / 2.0)
                for y in (-size[1] / 2.0, size[1] / 2.0)
                for x in (-size[0] / 2.0, size[0] / 2.0)
            ]
        )
        vertices = corners
        faces = np.asarray(
            [
                (0, 2, 3),
                (0, 3, 1),  # bottom
                (4, 5, 7),
                (4, 7, 6),  # top
                (0, 1, 5),
                (0, 5, 4),
                (1, 3, 7),
                (1, 7, 5),
                (3, 2, 6),
                (3, 6, 7),
                (2, 0, 4),
                (2, 4, 6),
            ],
            dtype=np.int64,
        )
    return np.asarray(vertices @ turn.T + centre, dtype=np.float64), faces


def _extruded(
    outline: npt.NDArray[np.float64], z_low: float, z_high: float
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.int64]]:
    """The prism over a closed outline in the venue's plane, between two heights."""
    count = outline.shape[0]
    bottom = np.column_stack((outline, np.full(count, z_low)))
    top = np.column_stack((outline, np.full(count, z_high)))
    vertices = np.vstack((bottom, top))
    cap = _triangulate(outline)
    faces = [
        *_sides(count),
        *((low + count, middle + count, high + count) for low, middle, high in cap),  # top, up
        *((high, middle, low) for low, middle, high in cap),  # bottom, facing down
    ]
    return vertices, np.asarray(faces, dtype=np.int64)


def _sides(count: int) -> list[tuple[int, int, int]]:
    """The walls joining each edge of the bottom outline to the top one."""
    return [
        triangle
        for index in range(count)
        for triangle in (
            (index, (index + 1) % count, count + (index + 1) % count),
            (index, count + (index + 1) % count, count + index),
        )
    ]


def _triangulate(outline: npt.NDArray[np.float64]) -> list[tuple[int, int, int]]:
    """Cut a simple outline (one that does not cross itself) into triangles, by clipping ears."""
    count = outline.shape[0]
    order = list(range(count))
    area = sum(
        float(
            outline[index, 0] * outline[(index + 1) % count, 1]
            - outline[(index + 1) % count, 0] * outline[index, 1]
        )
        for index in range(count)
    )
    if area < 0.0:
        order.reverse()  # counter-clockwise from here on
    triangles: list[tuple[int, int, int]] = []
    while len(order) > 3:
        ear = None
        for place, middle in enumerate(order):
            before, after = order[place - 1], order[(place + 1) % len(order)]
            a, b, c = outline[before], outline[middle], outline[after]
            if (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) <= 1e-12:
                continue  # a corner that turns the wrong way, or three points in a line
            if any(
                _inside_triangle(outline[other], a, b, c)
                for other in order
                if other not in (before, middle, after)
            ):
                continue
            ear = place
            break
        if ear is None:
            break  # a degenerate outline: the walls are still closed by the caps' remaining fan
        place = ear
        triangles.append((order[place - 1], order[place], order[(place + 1) % len(order)]))
        order.pop(place)
    if len(order) == 3:
        triangles.append((order[0], order[1], order[2]))
    return triangles


def _inside_triangle(
    point: npt.NDArray[np.float64],
    a: npt.NDArray[np.float64],
    b: npt.NDArray[np.float64],
    c: npt.NDArray[np.float64],
) -> bool:
    def turn(origin: npt.NDArray[np.float64], to: npt.NDArray[np.float64]) -> float:
        return float(
            (to[0] - origin[0]) * (point[1] - origin[1])
            - (to[1] - origin[1]) * (point[0] - origin[0])
        )

    return turn(a, b) > 1e-12 and turn(b, c) > 1e-12 and turn(c, a) > 1e-12


def _rotation(rotation_deg: Sequence[float]) -> npt.NDArray[np.float64]:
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


def _write_sionna_trace(
    params: dict[str, Any], losses: list[list[float]], out_dir: Path
) -> tuple[MaterializedIrKind, Path, str]:
    """Write what Sionna RT found as a ``CHANNEL_TRACE_TENSOR``, named as its work: one row for
    each link at each sample time, with the loss of the link as its ends stand then."""
    schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    columns: dict[str, list[Any]] = {name: [] for name in schema.names}
    times = [float(value) for value in params["sample_times_s"]]
    for link, link_losses in zip(params["links"], losses, strict=True):
        for value, loss in zip(times, link_losses, strict=True):
            columns["src_node_id"].append(str(link["src_node_id"]))
            columns["src_interface_id"].append(str(link.get("src_interface_id", "")))
            columns["dst_node_id"].append(str(link["dst_node_id"]))
            columns["dst_interface_id"].append(str(link.get("dst_interface_id", "")))
            columns["sim_time_s"].append(value)
            columns["path_loss_db"].append(float(loss))
            for name in (
                "sinr_db",
                "ref_signal_power_dbm",
                "noise_plus_interference_dbm",
                "ref_signal_psd_dbm_per_hz",
                "noise_plus_interference_psd_dbm_per_hz",
                "psd_freq_centers_hz",
                "psd_bin_bandwidth_hz",
            ):
                columns[name].append(None)
            columns["sample_source"].append("model")
    table = pa.table(
        {name: pa.array(values, type=schema.field(name).type) for name, values in columns.items()},
        schema=schema,
    ).replace_schema_metadata({METHOD_METADATA_KEY.encode("utf-8"): SIONNA_METHOD.encode("utf-8")})
    path = out_dir / "sionna_rt_channel_trace.parquet"
    write_trace_with_metadata(table, path)
    return MaterializedIrKind.CHANNEL_TRACE_TENSOR, path, IR_SCHEMA_VERSION


def sionna_rt_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the adapter is registered and locked into a
    ``BuildPlan``."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="plugins_examples.sionna_rt_adapter:SionnaRtMaterializer",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical(
            {"requirements": ["numpy>=2.0", "pyarrow>=18.0"], "optional": ["sionna>=2.0.0"]}
        ),
        produces_ir_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        requires_gpu=False,  # the built-in ray caster is the fallback; Sionna RT is opt-in per host
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULTS",
    "DISABLED",
    "ERROR",
    "FALLBACK_REASON_KEY",
    "NOT_INSTALLED",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "SIONNA_METHOD",
    "SIONNA_SEED",
    "SionnaRtMaterializer",
    "is_sionna_rt_available",
    "mesh_geometry",
    "sionna_rt_manifest",
]
