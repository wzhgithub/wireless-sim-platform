"""Sionna RT traces a link whose end moves once at each sample time (seam:
``plugins_examples.sionna_rt_adapter``).

The adapter used to put every place a link's ends held at any sample time into one scene, and to
ask ``sionna.rt.PathSolver`` for the channels among all of them: with ``L`` links and ``T`` sample
times that is ``T x L`` transmitters against as many receivers, or ``T^2 x L^2`` channels, where
``T x L^2`` are wanted. Now the venue's bodies are built once, and each sample time is solved with
the places of that time alone; a sample time whose places repeat an earlier one is not solved again.

A stand-in for ``sionna.rt`` 2.2.1 records every call of its path solver: which transmitters and
receivers the scene held, and which objects stood in it. It gives each ``(receiver, transmitter)``
pair a channel of its own, from the distance between the two, so that a loss written at the wrong
sample shows. The channel has six axes, as Sionna RT's have, and comes back in single precision.

``test_geometry_propagation.py`` shows the same adapter speaking the interface of sionna-rt 2.2.1
to a stand-in that mirrors it more closely, and falling back on the built-in ray caster for every
reason there is.
"""

from __future__ import annotations

import math
import sys
import types
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from plugins_examples.geometry_propagation import (
    METHOD_METADATA_KEY,
    GeometryPropagationMaterializer,
)
from plugins_examples.sionna_rt_adapter import (
    DISABLED,
    FALLBACK_REASON_KEY,
    NOT_INSTALLED,
    SionnaRtMaterializer,
)
from wsim.contracts import MaterializedIrKind, VenueObstacle
from wsim.materializer import read_ir_parquet
from wsim.store.rng import SeededRng

Point = tuple[float, float, float]
Position = list[float]

TIMES = [float(second) for second in range(10)]
BODIES = (
    VenueObstacle(obstacle_id="hall", position_m=(50.0, 0.0, 5.0), size_m=(10.0, 20.0, 10.0)),
    VenueObstacle(obstacle_id="tower", position_m=(20.0, 40.0, 20.0), size_m=(2.0, 2.0, 40.0)),
    VenueObstacle(
        obstacle_id="column",
        shape="cylinder",
        position_m=(80.0, 30.0, 6.0),
        size_m=(2.0, 2.0, 12.0),
        material="metal",
    ),
)


# -- The stand-in for sionna.rt ------------------------------------------------------------------


class Solve:
    """One call of the path solver: what the scene held when it was made."""

    def __init__(self, scene: FakeScene) -> None:
        self.transmitters = [position for kind, position in scene.radios.values() if kind == "tx"]
        self.receivers = [position for kind, position in scene.radios.values() if kind == "rx"]
        self.objects = list(scene.objects)
        self.frequency = scene.frequency

    @property
    def pairs(self) -> int:
        return len(self.transmitters) * len(self.receivers)


class FakeScene:
    """An empty scene of Sionna RT, which takes a frequency, two antenna arrays and what is added:
    radio devices, or objects over a mesh. A name serves one thing in a scene."""

    def __init__(self, owner: FakeSionnaRt) -> None:
        self._owner = owner
        self._owner.scenes.append(self)
        self.frequency: Any = None
        self.tx_array: Any = None
        self.rx_array: Any = None
        self.radios: dict[str, tuple[str, Position]] = {}
        self.objects: list[Any] = []
        if owner.removable:
            self.remove = self._remove

    def add(self, item: Any) -> None:
        things = item if isinstance(item, (list, tuple)) else [item]
        if any(not isinstance(thing, FakeRadio) for thing in things):
            self._owner.object_adds += 1  # the venue's bodies are put in together
        for thing in things:
            if isinstance(thing, FakeRadio):
                assert thing.name not in self.radios and thing.name not in [
                    obj.name for obj in self.objects
                ], "a name serves one thing in a scene"
                self.radios[thing.name] = (thing.kind, list(thing.position))
            else:
                self.objects.append(thing)

    def _remove(self, name: str) -> None:
        assert name in self.radios, f"nothing named {name!r} is in the scene to remove"
        del self.radios[name]
        self._owner.removed.append(name)


class FakeRadio:
    def __init__(self, kind: str, name: str, position: Sequence[float], **_ignored: Any) -> None:
        self.kind, self.name, self.position = kind, name, list(position)


class FakeMeshParameters:
    """The mapping ``mitsuba.traverse`` returns for a mesh: written to, then committed."""

    def __setitem__(self, key: str, value: Any) -> None:
        pass

    def update(self) -> None:
        pass


class FakeMitsuba(types.ModuleType):
    """A stand-in for ``mitsuba`` that counts the meshes it is asked for."""

    def __init__(self) -> None:
        super().__init__("mitsuba")
        self.meshes = 0

    def Mesh(self, name: str, **_counts: Any) -> Any:
        self.meshes += 1
        return types.SimpleNamespace(name=name)

    def traverse(self, mesh: Any) -> FakeMeshParameters:
        return FakeMeshParameters()


class Paths:
    def __init__(self, gains: np.ndarray) -> None:
        self._gains = gains

    def cir(self, *, normalize_delays: bool = True, out_type: str = "numpy") -> tuple[Any, Any]:
        assert normalize_delays and out_type == "numpy"
        return self._gains, np.zeros_like(self._gains, dtype=np.float32)


class FakeSionnaRt(types.ModuleType):
    """A stand-in for ``sionna.rt`` 2.2.1 with the surface the adapter uses.

    ``PathSolver`` is constructed with ``deterministic`` and called once per scene. Every
    ``(receiver, transmitter)`` pair gets a channel whose power is ``1 / (1 + d^2)`` for the
    distance ``d`` between the two, unless the pair is in ``silent``, which gets no path at all.
    """

    def __init__(
        self, *, removable: bool = True, silent: Callable[[Position], bool] = lambda _: False
    ) -> None:
        super().__init__("sionna.rt")
        self.removable = removable
        self.silent = silent
        self.scenes: list[FakeScene] = []
        self.solves: list[Solve] = []
        self.removed: list[str] = []
        self.object_adds = 0
        self.solver_options: list[dict[str, Any]] = []
        outer = self

        class PathSolver:
            def __init__(self, deterministic: bool = False) -> None:
                assert deterministic, (
                    "one scene is one trace only in the solver's deterministic mode"
                )

            def __call__(self, scene: FakeScene, **options: Any) -> Paths:
                outer.solver_options.append(options)
                solve = Solve(scene)
                outer.solves.append(solve)
                gains = np.zeros(
                    (len(solve.receivers), 1, len(solve.transmitters), 1, 1, 1), dtype=np.complex64
                )
                for receiver, target in enumerate(solve.receivers):
                    for transmitter, source in enumerate(solve.transmitters):
                        distance = math.dist(source, target)
                        power = 0.0 if outer.silent(target) else 1.0 / (1.0 + distance * distance)
                        gains[receiver, 0, transmitter, 0, 0, 0] = math.sqrt(power)
                return Paths(gains)

        def transmitter(name: str, position: Sequence[float], **_ignored: Any) -> FakeRadio:
            return FakeRadio("tx", name, position)

        def receiver(name: str, position: Sequence[float], **_ignored: Any) -> FakeRadio:
            return FakeRadio("rx", name, position)

        def scene_object(mi_mesh: Any, name: str, radio_material: Any) -> Any:
            return types.SimpleNamespace(mi_mesh=mi_mesh, name=name, radio_material=radio_material)

        def radio_material(name: str, itu_type: str) -> Any:
            return types.SimpleNamespace(name=name, itu_type=itu_type)

        self.Scene = lambda: FakeScene(outer)
        self.Transmitter = transmitter
        self.Receiver = receiver
        self.SceneObject = scene_object
        self.ITURadioMaterial = radio_material
        self.PlanarArray = lambda **_ignored: "isotropic"
        self.PathSolver = PathSolver


@contextmanager
def sionna_rt(fake: FakeSionnaRt | None) -> Iterator[tuple[FakeSionnaRt, FakeMitsuba]]:
    """Puts ``fake`` where the adapter imports ``sionna.rt`` from, with a Mitsuba beside it. With
    ``None``, Sionna RT is not installed."""
    package = types.ModuleType("sionna")
    package.__path__ = []
    mitsuba = FakeMitsuba()
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "sionna", package if fake is not None else None)
        patched.setitem(sys.modules, "sionna.rt", fake if fake is not None else None)
        patched.setitem(sys.modules, "mitsuba", mitsuba)
        yield (fake, mitsuba) if fake is not None else (FakeSionnaRt(), mitsuba)


# -- What the adapter is given -------------------------------------------------------------------


def walk(east: float, north: float, speed_mps: float) -> dict[str, Any]:
    """The mobility of an end that walks straight at ``speed_mps``, as a scenario names it."""
    return {
        "type": "mob.waypoints.v1",
        "version": "1.0.0",
        "params": {
            "waypoints_m": [[0.0, 0.0, 0.0], [east, north, 0.0]],
            "speed_mps": speed_mps,
            "closed_loop": False,
        },
    }


def link(
    source: str,
    target: str,
    start: Sequence[float],
    end: Sequence[float],
    **more: Any,
) -> dict[str, Any]:
    return {
        "src_node_id": source,
        "src_interface_id": "rf0",
        "dst_node_id": target,
        "dst_interface_id": "rf0",
        "src_position_m": list(start),
        "dst_position_m": list(end),
        **more,
    }


def parameters(links: Sequence[Mapping[str, Any]], **more: Any) -> dict[str, Any]:
    return {
        "frequency_hz": 2.4e9,
        "sample_times_s": list(TIMES),
        "links": [dict(each) for each in links],
        "obstacles": [body.model_dump(mode="json") for body in BODIES],
        **more,
    }


#: Two links whose ends walk: ``a`` walks north at 1 m/s towards the ``b`` that stands still, and
#: ``d`` walks east at 4 m/s away from the ``c`` that stands still on a mast. No two places are
#: alike at any sample time, so each sample time has two transmitters and two receivers.
MOVING = (
    link("a", "b", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5), src_mobility=walk(0.0, 9.0, 1.0)),
    link("c", "d", (0.0, 0.0, 30.0), (0.0, 60.0, 1.5), dst_mobility=walk(36.0, 0.0, 4.0)),
)


def source_at(item: Mapping[str, Any], time: float) -> Position:
    return _at(item["src_position_m"], item.get("src_mobility"), time)


def target_at(item: Mapping[str, Any], time: float) -> Position:
    return _at(item["dst_position_m"], item.get("dst_mobility"), time)


def _at(position: Sequence[float], mobility: Mapping[str, Any] | None, time: float) -> Position:
    if mobility is None:
        return [float(value) for value in position]
    corner = mobility["params"]["waypoints_m"][-1]
    length = math.hypot(corner[0], corner[1])
    step = min(mobility["params"]["speed_mps"] * time, length) / length
    return [float(position[axis]) + step * corner[axis] for axis in range(3)]


def loss_between(source: Sequence[float], target: Sequence[float]) -> float:
    """The loss the stand-in gives a pair: ten times the logarithm of one and its distance."""
    return 10.0 * math.log10(1.0 + math.dist(source, target) ** 2)


def traced(
    parameters: dict[str, Any], out: Path
) -> tuple[dict[tuple[str, float], float], dict[str, str], pa.Table]:
    """The trace the adapter writes for ``parameters`` into ``out``: the loss of every
    ``(destination, sample time)``, its file metadata and its table."""
    out.mkdir(parents=True, exist_ok=True)
    kind, path, version = SionnaRtMaterializer().materialize(
        parameters, {}, SeededRng(0, "test"), out
    )
    assert kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR and version == "1.0"
    table = read_ir_parquet(path=path, expected_kind=kind, expected_schema_version=version)
    metadata = {
        key.decode(): value.decode() for key, value in (pq.read_schema(path).metadata or {}).items()
    }
    return (
        {(row["dst_node_id"], row["sim_time_s"]): row["path_loss_db"] for row in table.to_pylist()},
        metadata,
        table,
    )


def builtin(parameters: dict[str, Any], out: Path) -> list[dict[str, Any]]:
    out.mkdir(parents=True, exist_ok=True)
    _, path, _ = GeometryPropagationMaterializer().materialize(
        parameters, {}, SeededRng(0, "test"), out
    )
    rows = read_ir_parquet(
        path=path,
        expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        expected_schema_version="1.0",
    ).to_pylist()
    return cast(list[dict[str, Any]], rows)


# -- Moving links -------------------------------------------------------------------------------


def test_moving_links_are_solved_once_a_sample_time_with_the_places_of_that_time_alone(
    tmp_path: Path,
) -> None:
    """Two walking links over ten sample times are ten calls of the solver. Each sees the two
    transmitters and the two receivers of that sample time: forty channels in all, where the one
    pooled scene of before had a hundred and twenty-one."""
    with sionna_rt(FakeSionnaRt()) as (fake, _):
        traced(parameters(MOVING), tmp_path / "moving")

    assert len(fake.solves) == len(TIMES)
    for index, solve in enumerate(fake.solves):
        time = TIMES[index]
        assert solve.transmitters == [source_at(MOVING[0], time), source_at(MOVING[1], time)]
        assert solve.receivers == [target_at(MOVING[0], time), target_at(MOVING[1], time)]
        assert solve.frequency == 2.4e9
    assert sum(solve.pairs for solve in fake.solves) == len(TIMES) * len(MOVING) ** 2 == 40


def test_moving_links_get_the_loss_of_their_own_places_at_each_sample(tmp_path: Path) -> None:
    with sionna_rt(FakeSionnaRt()):
        losses, metadata, _ = traced(parameters(MOVING), tmp_path / "moving")

    assert metadata[METHOD_METADATA_KEY] == "sionna_rt" and FALLBACK_REASON_KEY not in metadata
    for item in MOVING:
        for time in TIMES:
            wanted = loss_between(source_at(item, time), target_at(item, time))
            assert losses[item["dst_node_id"], time] == pytest.approx(wanted, rel=1e-5), (
                item,
                time,
            )


def test_the_bodies_of_the_venue_are_built_once_however_many_sample_times_there_are(
    tmp_path: Path,
) -> None:
    with sionna_rt(FakeSionnaRt()) as (fake, mitsuba):
        traced(parameters(MOVING), tmp_path / "bodies")

    assert mitsuba.meshes == len(BODIES)
    assert fake.object_adds == 1  # they were put into one scene, and left there
    for solve in fake.solves:
        assert [obj.name for obj in solve.objects] == [
            f"obstacle-{index}" for index in range(len(BODIES))
        ]
    assert [obj.radio_material.itu_type for obj in fake.solves[0].objects] == [
        "concrete",
        "concrete",
        "metal",
    ]


def test_a_scene_that_cannot_remove_a_radio_is_made_anew_with_the_same_objects(
    tmp_path: Path,
) -> None:
    """Where the scene has no ``remove``, a fresh one is made for each sample time, and the
    objects built once are put into each of them."""
    with sionna_rt(FakeSionnaRt(removable=False)) as (fake, mitsuba):
        traced(parameters(MOVING), tmp_path / "fresh")

    assert len(fake.scenes) == len(fake.solves) == len(TIMES)
    assert fake.object_adds == len(TIMES) and mitsuba.meshes == len(BODIES)
    first = fake.solves[0].objects
    for solve in fake.solves:
        assert all(obj is earlier for obj, earlier in zip(solve.objects, first, strict=True))


def test_a_scene_that_can_remove_a_radio_keeps_the_objects_and_changes_the_radios(
    tmp_path: Path,
) -> None:
    """Where the scene has a ``remove``, the radios of the sample time before are taken out by name
    before those of the next are put in, and the objects are put in once."""
    with sionna_rt(FakeSionnaRt()) as (fake, mitsuba):
        traced(parameters(MOVING), tmp_path / "removed")

    assert len(fake.scenes) == 1 and fake.object_adds == 1 and mitsuba.meshes == len(BODIES)
    names = ["rx-0", "rx-1", "tx-0", "tx-1"]
    assert len(fake.removed) == (len(TIMES) - 1) * len(names)
    for index in range(len(TIMES) - 1):
        taken = fake.removed[index * len(names) : (index + 1) * len(names)]
        assert sorted(taken) == names
    assert len(fake.solves[0].transmitters) == len(fake.solves[0].receivers) == len(MOVING)


# -- Links that stand still, and sample times that repeat ------------------------------------------


def test_links_that_stand_still_are_solved_once_for_the_whole_trace(tmp_path: Path) -> None:
    """Every sample time of a still scene has the places of the first, so the solver is called once
    and the loss of each link is written at every sample time."""
    still = (
        link("a", "b", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5)),
        link("a", "c", (0.0, 0.0, 1.5), (0.0, 60.0, 1.5)),
    )

    with sionna_rt(FakeSionnaRt()) as (fake, _):
        losses, _, _ = traced(parameters(still), tmp_path / "still")

    (solve,) = fake.solves
    assert solve.transmitters == [[0.0, 0.0, 1.5]]  # both links start from the same place
    assert solve.receivers == [[100.0, 0.0, 1.5], [0.0, 60.0, 1.5]]
    for item in still:
        wanted = loss_between(
            _at(item["src_position_m"], None, 0.0), _at(item["dst_position_m"], None, 0.0)
        )
        assert [losses[item["dst_node_id"], time] for time in TIMES] == pytest.approx(
            [wanted] * len(TIMES), rel=1e-5
        )


def test_a_sample_time_whose_places_repeat_an_earlier_one_is_not_solved_again(
    tmp_path: Path,
) -> None:
    """A walking end whose speed is nothing stands where the link places it at every sample time:
    the ten sample times are one scene, solved once."""
    standing = (
        link("a", "b", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5), dst_mobility=walk(9.0, 0.0, 0.0)),
    )

    with sionna_rt(FakeSionnaRt()) as (fake, _):
        losses, _, _ = traced(parameters(standing), tmp_path / "standing")

    assert len(fake.solves) == 1
    assert [losses["b", time] for time in TIMES] == pytest.approx(
        [loss_between([0.0, 0.0, 1.5], [100.0, 0.0, 1.5])] * len(TIMES), rel=1e-5
    )


def test_a_still_link_beside_a_walking_one_is_solved_at_every_sample_time_of_the_walk(
    tmp_path: Path,
) -> None:
    """The scene of a sample time is all the links as they stand then: a link that stands still is
    in each of them, and its loss is the same at each."""
    mast = [0.0, 60.0, 25.0]
    links = (link("a", "c", (0.0, 0.0, 1.5), mast), MOVING[1])

    with sionna_rt(FakeSionnaRt()) as (fake, _):
        losses, _, _ = traced(parameters(links), tmp_path / "beside")

    assert len(fake.solves) == len(TIMES)
    for index, solve in enumerate(fake.solves):
        assert solve.transmitters == [[0.0, 0.0, 1.5], [0.0, 0.0, 30.0]]
        assert solve.receivers == [mast, target_at(MOVING[1], TIMES[index])]
    still = loss_between([0.0, 0.0, 1.5], mast)
    assert [losses["c", time] for time in TIMES] == pytest.approx([still] * len(TIMES), rel=1e-5)


def test_ends_that_stand_in_one_place_are_one_radio_however_the_zero_is_signed(
    tmp_path: Path,
) -> None:
    """Three links that start from the same place share a transmitter, also where one writes the
    place with a negative zero; the two places they end at are two receivers."""
    shared = (
        link("a", "b", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5)),
        link("c", "d", (-0.0, 0.0, 1.5), (100.0, -0.0, 1.5)),
        link("e", "f", (0.0, -0.0, 1.5), (0.0, 60.0, 1.5)),
    )

    with sionna_rt(FakeSionnaRt()) as (fake, _):
        traced(parameters(shared), tmp_path / "shared")

    (solve,) = fake.solves
    assert len(solve.transmitters) == 1 and len(solve.receivers) == 2


def test_an_end_that_reaches_the_end_of_its_route_is_not_solved_again_while_it_stays(
    tmp_path: Path,
) -> None:
    """A route 9 m long walked at 4.5 m/s is at its end after two seconds. Of five sample times the
    last three find the end at the same place, so they are one scene with the third."""
    moments = [0.0, 1.0, 2.0, 3.0, 4.0]
    walking = (
        link("a", "b", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5), src_mobility=walk(9.0, 0.0, 4.5)),
    )

    with sionna_rt(FakeSionnaRt()) as (fake, _):
        losses, _, _ = traced(parameters(walking, sample_times_s=moments), tmp_path / "route")

    assert len(fake.solves) == 3
    assert losses["b", 2.0] == pytest.approx(losses["b", 3.0], abs=1e-9)
    assert losses["b", 2.0] == pytest.approx(losses["b", 4.0], abs=1e-9)
    assert losses["b", 0.0] != pytest.approx(losses["b", 2.0])


# -- Falling back -------------------------------------------------------------------------------


def test_a_sample_time_for_which_sionna_rt_finds_no_path_sends_the_whole_trace_to_the_caster(
    tmp_path: Path,
) -> None:
    """A link without a path at one sample time out of ten has no loss for that sample, and none is
    invented: the whole trace is the built-in caster's, and says why."""
    at_four_seconds = target_at(MOVING[1], 4.0)
    with sionna_rt(FakeSionnaRt(silent=lambda target: target == at_four_seconds)):
        losses, metadata, table = traced(parameters(MOVING), tmp_path / "silent")
    expected = builtin(parameters(MOVING), tmp_path / "builtin")

    assert metadata[METHOD_METADATA_KEY] == "builtin_ray_caster"
    assert metadata[FALLBACK_REASON_KEY].startswith("sionna_rt_no_path")
    assert "c" in metadata[FALLBACK_REASON_KEY] and "d" in metadata[FALLBACK_REASON_KEY]
    assert table.to_pylist() == expected
    assert len(losses) == len(MOVING) * len(TIMES)


def test_sionna_rt_switched_off_or_absent_leaves_the_solver_alone(tmp_path: Path) -> None:
    with sionna_rt(FakeSionnaRt()) as (fake, mitsuba):
        _, off, _ = traced(parameters(MOVING, use_sionna_rt=False), tmp_path / "off")
    with sionna_rt(None) as (absent, absent_mitsuba):
        _, missing, _ = traced(parameters(MOVING), tmp_path / "absent")

    assert fake.solves == [] and mitsuba.meshes == 0
    assert off[FALLBACK_REASON_KEY] == DISABLED
    assert missing[FALLBACK_REASON_KEY] == NOT_INSTALLED
