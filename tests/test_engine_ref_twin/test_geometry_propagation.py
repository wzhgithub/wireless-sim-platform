"""3D geometry occlusion: ``plugins_examples.geometry_propagation`` and the Sionna RT adapter.

Rays are cast by hand through boxes, extruded polygons and cylinders and checked against where
they pass. The materializer's ``CHANNEL_TRACE_TENSOR`` is checked against a budget by hand, run on
the reference engine, and the Sionna RT adapter is shown to delegate where Sionna RT is to be had
and to fall back, byte for byte, on the built-in ray caster where it is not.

Seams: the plugin's manifest compiles through ``compile_scenario`` (S1) and its IR is run on
``ReferenceDiscreteEventAdapter`` (S2).
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import json
import math
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, value_of

from plugins_examples.geometry_propagation import (
    METHOD_METADATA_KEY,
    OCCLUSIONS_METADATA_KEY,
    GeometryPropagationMaterializer,
    RayOcclusionResult,
    geometry_propagation_manifest,
    trace_ray_occlusion,
)
from plugins_examples.sionna_rt_adapter import (
    FALLBACK_REASON_KEY,
    SionnaRtMaterializer,
    is_sionna_rt_available,
    mesh_geometry,
    sionna_rt_manifest,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ChannelAuthorityMode,
    CollectedDataAsset,
    DataAssetKind,
    MaterializedIrKind,
    PluginKind,
    SchemaValidationError,
    VenueObstacle,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.materializer import MaterializationRunner, read_ir_parquet
from wsim.store import SqliteArtifactStore

from .support import SHORT_PACKET_BYTES, access_profile, seeded_rng

FREQUENCY_HZ = 2.4e9
WAVELENGTH_M = 299_792_458.0 / FREQUENCY_HZ
BUILTIN = "builtin_ray_caster"
HALL = VenueObstacle(
    obstacle_id="hall", position_m=(50.0, 0.0, 5.0), size_m=(10.0, 20.0, 10.0), attenuation_db=15.0
)
TOWER = VenueObstacle(
    obstacle_id="tower", position_m=(50.0, 0.0, 20.0), size_m=(2.0, 2.0, 40.0), attenuation_db=60.0
)
AT_GROUND = (0.0, 0.0, 1.5)
FAR_END = (100.0, 0.0, 1.5)


def cast(p0: Any, p1: Any, obstacles: Any) -> RayOcclusionResult:
    return trace_ray_occlusion(p0, p1, obstacles, frequency_hz=FREQUENCY_HZ)


def free_space_loss_db(distance_m: float) -> float:
    return 20.0 * math.log10(4.0 * math.pi * distance_m * FREQUENCY_HZ / 299_792_458.0)


def knife_edge_loss_db(height_m: float, near_m: float, far_m: float) -> float:
    """Loss over a knife edge standing ``height_m`` above the line between two points."""
    nu = height_m * math.sqrt(2.0 / WAVELENGTH_M * (1.0 / near_m + 1.0 / far_m))
    if nu <= -0.78:
        return 0.0
    return 6.9 + 20.0 * math.log10(math.sqrt((nu - 0.1) ** 2 + 1.0) + nu - 0.1)


# -- the pure helper -------------------------------------------------------------------------------


def test_a_ray_that_meets_nothing_is_not_occluded_and_loses_nothing() -> None:
    result = cast((0.0, 0.0, 30.0), (100.0, 0.0, 30.0), [HALL])

    assert result.occluded is False
    assert result.occluding_obstacle_ids == ()
    assert result.total_attenuation_db == 0.0


def test_a_ray_through_two_bodies_names_both_and_loses_the_cheaper_way_past_them() -> None:
    result = cast(AT_GROUND, FAR_END, [HALL, TOWER])

    # Through both costs 15 dB + 60 dB. Over the tower's top edge, 38.5 m above the line halfway,
    # costs the knife-edge loss; the wave takes whichever is cheaper.
    around = knife_edge_loss_db(height_m=38.5, near_m=50.0, far_m=50.0)
    assert result.occluded is True
    assert result.occluding_obstacle_ids == ("hall", "tower")
    assert result.penetration_db == pytest.approx(75.0)
    assert result.diffraction_db == pytest.approx(around)
    assert result.total_attenuation_db == pytest.approx(min(75.0, around))


def test_a_box_is_met_only_inside_its_extent_on_every_axis() -> None:
    through = cast(AT_GROUND, FAR_END, [HALL])
    beside = cast((0.0, 15.0, 1.5), (100.0, 15.0, 1.5), [HALL])
    above = cast((0.0, 0.0, 11.0), (100.0, 0.0, 11.0), [HALL])
    below = cast((0.0, 0.0, -5.0), (100.0, 0.0, -5.0), [HALL])
    short = cast((60.0, 0.0, 1.5), FAR_END, [HALL])
    grazing = cast((0.0, 10.5, 1.5), (100.0, 9.5, 1.5), [HALL])  # a corner's worth inside

    assert through.occluded and through.occluding_obstacle_ids == ("hall",)
    assert not beside.occluded and not above.occluded and not below.occluded
    assert not short.occluded  # the ray starts beyond the hall
    assert grazing.occluded


def test_an_oriented_box_is_met_where_it_stands_after_its_rotation() -> None:
    slab = VenueObstacle(obstacle_id="slab", position_m=(50.0, 0.0, 5.0), size_m=(2.0, 30.0, 2.0))
    turned = slab.model_copy(update={"rotation_deg": (0.0, 0.0, 45.0)})
    along_y_at_52 = ((52.0, -50.0, 5.0), (52.0, 50.0, 5.0))
    along_x = ((0.0, 0.0, 5.0), (100.0, 0.0, 5.0))

    # Upright, the slab is 2 m wide along x, so a ray at x = 52 misses it; turned by 45 degrees
    # about the vertical, its long side reaches x = 52 and the ray meets it.
    assert not cast(*along_y_at_52, [slab]).occluded
    assert cast(*along_y_at_52, [turned]).occluded
    # A ray along x through the centre meets both.
    assert cast(*along_x, [slab]).occluded and cast(*along_x, [turned]).occluded


def test_an_extruded_polygon_is_met_inside_its_footprint_and_between_its_base_and_top() -> None:
    wedge = VenueObstacle(
        obstacle_id="wedge",
        shape="polygon",
        position_m=(0.0, 0.0, 2.0),
        size_m=(1.0, 1.0, 2.0),
        footprint_m=((20.0, -10.0), (80.0, -10.0), (80.0, 30.0)),
        attenuation_db=12.0,
    )

    inside = cast((50.0, 0.0, 3.0), (60.0, 0.0, 3.0), [wedge])
    outside = cast((22.0, 0.0, 3.0), (30.0, 0.0, 3.0), [wedge])  # above its sloping edge
    under = cast((50.0, 0.0, 1.0), (60.0, 0.0, 1.0), [wedge])
    over = cast((50.0, 0.0, 4.5), (60.0, 0.0, 4.5), [wedge])

    assert inside.occluded and inside.occluding_obstacle_ids == ("wedge",)
    assert not outside.occluded and not under.occluded and not over.occluded


def test_a_concave_polygon_is_met_in_its_arms_and_not_in_its_notch() -> None:
    notch = VenueObstacle(
        obstacle_id="u-shape",
        shape="polygon",
        position_m=(0.0, 0.0, 0.0),
        size_m=(1.0, 1.0, 4.0),
        # A bar with a slot cut into it from below, open at the bottom of the U.
        footprint_m=(
            (10.0, 0.0),
            (40.0, 0.0),
            (40.0, 12.0),
            (60.0, 12.0),
            (60.0, 0.0),
            (90.0, 0.0),
            (90.0, 20.0),
            (10.0, 20.0),
        ),
        attenuation_db=10.0,
    )

    in_an_arm = cast((15.0, 4.0, 2.0), (25.0, 4.0, 2.0), [notch])
    in_the_slot = cast((45.0, 4.0, 2.0), (55.0, 4.0, 2.0), [notch])
    across_both_arms = cast((0.0, 4.0, 2.0), (100.0, 4.0, 2.0), [notch])

    assert in_an_arm.occluded
    assert not in_the_slot.occluded
    assert across_both_arms.occluded  # two separate crossings of one body count as one body
    assert across_both_arms.occluding_obstacle_ids == ("u-shape",)
    assert across_both_arms.total_attenuation_db == pytest.approx(10.0)


def test_a_cylinder_is_met_inside_its_radius_and_between_its_ends() -> None:
    column = VenueObstacle(
        obstacle_id="column",
        shape="cylinder",
        position_m=(50.0, 0.0, 6.0),
        size_m=(2.0, 2.0, 12.0),
        attenuation_db=12.0,
    )

    through_the_axis = cast((0.0, 0.0, 6.0), (100.0, 0.0, 6.0), [column])
    near_the_edge = cast((0.0, 0.9, 6.0), (100.0, 0.9, 6.0), [column])
    beside = cast((0.0, 1.2, 6.0), (100.0, 1.2, 6.0), [column])
    above = cast((0.0, 0.0, 13.0), (100.0, 0.0, 13.0), [column])

    assert through_the_axis.occluded and near_the_edge.occluded
    assert not beside.occluded and not above.occluded
    assert through_the_axis.occluding_obstacle_ids == ("column",)
    assert through_the_axis.total_attenuation_db == pytest.approx(12.0)


def test_a_very_opaque_tower_is_gone_around_when_its_top_edge_is_far_enough_from_both_ends() -> (
    None
):
    far_apart = cast(AT_GROUND, (200.0, 0.0, 1.5), [TOWER])
    close_by = cast((45.0, 0.0, 1.5), (55.0, 0.0, 1.5), [TOWER])

    around = knife_edge_loss_db(height_m=38.5, near_m=50.0, far_m=150.0)
    beside_it = knife_edge_loss_db(height_m=38.5, near_m=5.0, far_m=5.0)
    assert far_apart.penetration_db == pytest.approx(60.0)
    assert far_apart.diffraction_db == pytest.approx(around)
    assert around < 60.0
    assert far_apart.total_attenuation_db == pytest.approx(around)
    # Right beside the tower its edge is far steeper in the wave's terms, and costs more.
    assert close_by.diffraction_db == pytest.approx(beside_it)
    assert close_by.total_attenuation_db == pytest.approx(min(60.0, beside_it))
    assert close_by.total_attenuation_db > far_apart.total_attenuation_db


def test_a_body_that_attenuates_nothing_costs_nothing_however_it_is_crossed() -> None:
    glass = HALL.model_copy(update={"attenuation_db": 0.0})

    result = cast(AT_GROUND, FAR_END, [glass])

    assert result.occluded and result.occluding_obstacle_ids == ("hall",)
    assert result.total_attenuation_db == 0.0


def test_the_bodies_a_ray_meets_are_named_once_each_in_a_fixed_order() -> None:
    annex = VenueObstacle(
        obstacle_id="annex",
        position_m=(20.0, 0.0, 5.0),
        size_m=(4.0, 4.0, 10.0),
        attenuation_db=8.0,
    )

    result = cast(AT_GROUND, FAR_END, [HALL, TOWER, annex, HALL])

    assert result.occluding_obstacle_ids == ("annex", "hall", "tower")
    assert result.penetration_db == pytest.approx(83.0)


def test_a_ray_is_a_pure_function_of_its_endpoints_and_of_what_stands_in_its_way() -> None:
    before = HALL.model_dump()

    first = cast(AT_GROUND, FAR_END, [HALL, TOWER])
    again = cast(AT_GROUND, FAR_END, [HALL, TOWER])

    assert again == first and isinstance(first, RayOcclusionResult)
    assert HALL.model_dump() == before


def test_a_ray_of_no_length_meets_nothing_even_inside_a_body() -> None:
    inside = (50.0, 0.0, 1.5)

    result = trace_ray_occlusion(inside, inside, [HALL])

    assert result.occluded is False and result.total_attenuation_db == 0.0


def test_an_endpoint_inside_a_body_counts_as_crossing_it() -> None:
    result = cast((50.0, 0.0, 1.5), FAR_END, [HALL])

    assert result.occluded and result.total_attenuation_db == pytest.approx(15.0)


def test_a_ray_takes_the_venues_own_obstacles_or_the_same_ones_as_dicts() -> None:
    as_models = cast(AT_GROUND, FAR_END, [HALL, TOWER])
    as_dicts = cast(
        AT_GROUND, FAR_END, [HALL.model_dump(mode="json"), TOWER.model_dump(mode="json")]
    )

    assert as_dicts == as_models


# -- the materializer ------------------------------------------------------------------------------


def params(*, obstacles: tuple[VenueObstacle, ...] = (HALL, TOWER), **more: Any) -> dict[str, Any]:
    """Two links from ``a``: one to ``b`` through the obstacles, one to ``c`` clear of them."""
    return {
        "frequency_hz": FREQUENCY_HZ,
        "sample_times_s": [0.0, 1.0],
        "links": [
            {
                "src_node_id": "a",
                "src_interface_id": "rf0",
                "dst_node_id": "b",
                "dst_interface_id": "rf0",
                "src_position_m": list(AT_GROUND),
                "dst_position_m": list(FAR_END),
            },
            {
                "src_node_id": "a",
                "src_interface_id": "rf0",
                "dst_node_id": "c",
                "dst_interface_id": "rf0",
                "src_position_m": list(AT_GROUND),
                "dst_position_m": [0.0, 60.0, 1.5],
            },
        ],
        "obstacles": [obstacle.model_dump(mode="json") for obstacle in obstacles],
        **more,
    }


def materialize(
    plugin: Any, parameters: dict[str, Any], out_dir: Path
) -> tuple[Path, pa.Table, dict[str, str]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    kind, path, version = plugin.materialize(parameters, {}, seeded_rng(), out_dir)
    assert kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR and version == "1.0"
    table = read_ir_parquet(path, expected_kind=kind, expected_schema_version=version)
    metadata = {
        key.decode(): value.decode() for key, value in (pq.read_schema(path).metadata or {}).items()
    }
    return path, table, metadata


def losses_of(table: pa.Table, destination: str) -> list[float]:
    return sorted(
        row["path_loss_db"] for row in table.to_pylist() if row["dst_node_id"] == destination
    )


def test_the_materializer_writes_the_base_loss_plus_what_the_bodies_cost(tmp_path: Path) -> None:
    _, table, metadata = materialize(GeometryPropagationMaterializer(), params(), tmp_path / "out")

    blocked = cast(AT_GROUND, FAR_END, [HALL, TOWER])
    assert table.num_rows == 4  # two links at two sample times
    assert {row["sample_source"] for row in table.to_pylist()} == {"model"}
    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert losses_of(table, "c") == pytest.approx([free_space_loss_db(60.0)] * 2, abs=1e-9)
    assert losses_of(table, "b") == pytest.approx(
        [free_space_loss_db(100.0) + blocked.total_attenuation_db] * 2, abs=1e-9
    )
    # What each blocked sample met is recorded with the trace; the clear link is not among them.
    occlusions = json.loads(metadata[OCCLUSIONS_METADATA_KEY])
    assert set(occlusions) == {"a/rf0>b/rf0@0.0", "a/rf0>b/rf0@1.0"}
    assert occlusions["a/rf0>b/rf0@1.0"] == {
        "occluding_obstacle_ids": ["hall", "tower"],
        "penetration_db": pytest.approx(75.0),
        "diffraction_db": pytest.approx(blocked.diffraction_db),
        "total_attenuation_db": pytest.approx(blocked.total_attenuation_db),
    }


def test_the_materializer_takes_the_loss_model_it_is_given(tmp_path: Path) -> None:
    _, table, _ = materialize(
        GeometryPropagationMaterializer(),
        params(obstacles=(), path_loss_model="log_distance", exponent=2.5),
        tmp_path / "out",
    )

    assert losses_of(table, "c") == pytest.approx(
        [free_space_loss_db(1.0) + 25.0 * math.log10(60.0)] * 2, abs=1e-9
    )


def test_the_materializer_is_deterministic(tmp_path: Path) -> None:
    first, _, _ = materialize(GeometryPropagationMaterializer(), params(), tmp_path / "one")
    second, _, _ = materialize(GeometryPropagationMaterializer(), params(), tmp_path / "two")

    assert (
        hashlib.sha256(first.read_bytes()).hexdigest()
        == hashlib.sha256(second.read_bytes()).hexdigest()
    )


def test_without_bodies_the_trace_is_the_base_loss_alone(tmp_path: Path) -> None:
    _, table, metadata = materialize(
        GeometryPropagationMaterializer(), params(obstacles=()), tmp_path / "out"
    )

    assert sorted(set(losses_of(table, "b") + losses_of(table, "c"))) == pytest.approx(
        sorted({free_space_loss_db(100.0), free_space_loss_db(60.0)}), abs=1e-9
    )
    assert OCCLUSIONS_METADATA_KEY not in metadata


def test_the_materializers_manifest_declares_a_materialized_model_of_channel_traces() -> None:
    manifest = geometry_propagation_manifest()

    assert manifest.plugin_id == "plugins_examples.geometry_propagation"
    # The version is the tracer's own, not the one every official plugin shares: 1.0.0 traced a
    # link whose ends stood still, and the manifest changed when a link learned to follow a walk.
    assert manifest.version == "1.1.0"
    assert manifest.kind is PluginKind.MATERIALIZED_MODEL
    assert manifest.produces_ir_kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR
    assert (
        manifest.entrypoint
        == "plugins_examples.geometry_propagation:GeometryPropagationMaterializer"
    )


def test_a_body_that_is_not_a_venue_obstacle_is_refused_when_the_scenario_is_compiled(
    store: SqliteArtifactStore,
) -> None:
    manifest = geometry_propagation_manifest()
    plugins = {(manifest.plugin_id, manifest.version): manifest}
    builder = traced_link_builder(
        {**params(), "obstacles": [{"obstacle_id": "wall", "shape": "polygon"}]}
    )

    # A polygon without its footprint is no body a venue can hold.
    with pytest.raises(SchemaValidationError):
        compile_scenario(
            builder.build(),
            reference_capability_manifest(),
            plugins=plugins,
            assets={("site", "1.0.0"): _site_asset()},
            materialized_plugins={
                (manifest.plugin_id, manifest.version): GeometryPropagationMaterializer()
            },
            materializer=MaterializationRunner(store),
        )


def traced_link_builder(binding_params: dict[str, Any]) -> ScenarioBuilder:
    """A link ``a -> b`` measured by a channel trace, with the geometry plugin bound to it."""
    from wsim.contracts import BindingMap, DataBindingEntry, PluginBinding

    manifest = geometry_propagation_manifest()
    builder = ScenarioBuilder("geometry", duration_s=0.2)
    builder.with_propagation("prop.passthrough.v1", interference_coupling_exponent=3.0)
    builder.with_profiles(
        access_profile(
            "pair",
            stack_params={"frame_duration_s": 0.01, "slots_per_frame": 10},
            channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        )
    )
    builder.with_node("a", "pair", position=AT_GROUND)
    builder.with_node("b", "pair", position=FAR_END)
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.data_bindings.append(
        DataBindingEntry(
            asset_id="site",
            asset_version="1.0.0",
            binding_map=BindingMap(raw_to_node_id={"a": "a", "b": "b"}),
        )
    )
    builder.plugin_bindings["site"] = PluginBinding(
        instance_id="site",
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        params=binding_params,
    )
    return builder


def test_the_trace_the_materializer_writes_runs_on_the_reference_engine(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    def run(obstacles: tuple[VenueObstacle, ...]) -> list[float]:
        manifest = geometry_propagation_manifest()
        link_only = {
            "frequency_hz": FREQUENCY_HZ,
            "sample_times_s": [0.0, 1.0],
            "links": [params(obstacles=obstacles)["links"][0]],
            "obstacles": [obstacle.model_dump(mode="json") for obstacle in obstacles],
        }
        spec = traced_link_builder(link_only).build()
        plugins = {(manifest.plugin_id, manifest.version): manifest}
        assets = {("site", "1.0.0"): _site_asset()}
        plan = compile_scenario(
            spec,
            reference_capability_manifest(),
            plugins=plugins,
            assets=assets,
            materialized_plugins={
                (manifest.plugin_id, manifest.version): GeometryPropagationMaterializer()
            },
            materializer=MaterializationRunner(store),
        )
        assert [item.kind for item in plan.materialized_irs] == [
            MaterializedIrKind.CHANNEL_TRACE_TENSOR
        ]
        adapter = ReferenceDiscreteEventAdapter()
        ir_paths = {
            item.ir_id: store.verify_file_sha256(item.uri, item.artifact_sha256)
            for item in plan.materialized_irs
        }
        adapter.prepare(plan, ir_paths, 42)
        adapter.step_until(0.2)
        received = [
            record
            for record in adapter.collect_results().packet_records
            if record.src_node_id == "a"
        ]
        assert received
        return [value_of(record, "rx_power_dbm") for record in received]

    clear = run(())
    blocked = run((HALL,))

    expected_clear = 30.0 - free_space_loss_db(100.0)
    assert clear == pytest.approx([expected_clear] * len(clear), abs=1e-6)
    # The hall costs the wave exactly what the ray caster says it does, no more and no less.
    hall = cast(AT_GROUND, FAR_END, [HALL]).total_attenuation_db
    assert hall > 10.0
    assert blocked == pytest.approx([expected_clear - hall] * len(blocked), abs=1e-6)


def _site_asset() -> CollectedDataAsset:
    return CollectedDataAsset(
        asset_id="site",
        version="1.0.0",
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
        uri="memory://site",
        sha256="0" * 64,
    )


# -- a link whose end moves ------------------------------------------------------------------------


def walk(**params: Any) -> dict[str, Any]:
    """The mobility of an end that walks a route, as a scenario names ``mob.waypoints.v1``."""
    return {"type": "mob.waypoints.v1", "version": "1.0.0", "params": params}


#: A wall 40 m wide and 20 m deep across the ground, which a walking end passes behind.
WALL = VenueObstacle(
    obstacle_id="wall", position_m=(50.0, 0.0, 5.0), size_m=(40.0, 20.0, 10.0), attenuation_db=15.0
)
#: Where the walking end sets out: 60 m east of ``a`` and 42 m south of it.
WALK_START = (60.0, -42.0, 1.5)
#: Its route: 84 m north, at 4 m/s, in the twenty-one seconds the trace is cast over. The ray
#: from ``a`` crosses the wall while the end is within 20 m either side of ``a``'s latitude.
WALK_ROUTE: dict[str, Any] = walk(
    waypoints_m=[[0.0, 0.0, 0.0], [0.0, 84.0, 0.0]], speed_mps=4.0, closed_loop=False
)
WALK_TIMES = [float(second) for second in range(21)]
#: The seconds of the walk at whose sample the end is behind the wall: its latitude is −18 m
#: at 6 s and 18 m at 15 s, and no sample falls on the edge of the wall's shadow.
BEHIND_THE_WALL_S = range(6, 16)


def walking_params(mobility: dict[str, Any] = WALK_ROUTE, **more: Any) -> dict[str, Any]:
    """A link ``a -> b`` whose receiver ``b`` walks ``mobility`` from where the link places it,
    cast at every second from 0 s to 20 s past the wall."""
    link = {
        "src_node_id": "a",
        "src_interface_id": "rf0",
        "dst_node_id": "b",
        "dst_interface_id": "rf0",
        "src_position_m": list(AT_GROUND),
        "dst_position_m": list(WALK_START),
        "dst_mobility": mobility,
    }
    return {
        "frequency_hz": FREQUENCY_HZ,
        "sample_times_s": list(WALK_TIMES),
        "links": [link],
        "obstacles": [WALL.model_dump(mode="json")],
        **more,
    }


def samples_of(table: pa.Table, destination: str) -> list[tuple[float, float]]:
    """``(sim_time_s, path_loss_db)`` of the rows ending at ``destination``, in time order."""
    return sorted(
        (row["sim_time_s"], row["path_loss_db"])
        for row in table.to_pylist()
        if row["dst_node_id"] == destination
    )


def engine_mobility(mobility: dict[str, Any]) -> Any:
    """The engine's own mobility object for a route, as it moves the node that mounts it."""
    from wsim.contracts import ModelSpecRef
    from wsim.engine_ref.primitives import build_mobility

    return build_mobility(ModelSpecRef.model_validate(mobility))


def loss_to(where: Any) -> float:
    """The loss the caster charges from ``a`` to a receiver standing at ``where``."""
    walked = cast(AT_GROUND, where, [WALL]).total_attenuation_db
    distance = float(np.linalg.norm(np.asarray(where) - np.asarray(AT_GROUND)))
    return free_space_loss_db(distance) + walked


def test_a_link_whose_end_walks_is_traced_again_at_every_sample_time(tmp_path: Path) -> None:
    """One ray per sample time, from where the moving end stands at that instant: the loss is
    the law of the distance at that instant, with the wall's cost while the end is behind it."""
    _, table, metadata = materialize(
        GeometryPropagationMaterializer(), walking_params(), tmp_path / "out"
    )

    samples = samples_of(table, "b")
    assert [time for time, _ in samples] == WALK_TIMES  # one row a sample time, and no other
    for time, loss in samples:
        where = (WALK_START[0], WALK_START[1] + 4.0 * time, WALK_START[2])
        assert loss == pytest.approx(loss_to(where), abs=1e-9), time
        assert cast(AT_GROUND, where, [WALL]).occluded == (time in BEHIND_THE_WALL_S), time
    # The loss is not one loss written at every sample time: the walk crosses the wall's shadow.
    assert dict(samples)[0.0] != dict(samples)[9.0] != dict(samples)[20.0]
    # Before the wall the loss is the law of distance alone; behind it, 15 dB more.
    assert dict(samples)[5.0] == pytest.approx(free_space_loss_db(math.hypot(60.0, 22.0)), abs=1e-9)
    assert dict(samples)[9.0] - free_space_loss_db(math.hypot(60.0, 6.0)) == pytest.approx(15.0)
    # What each blocked sample met is recorded beside the trace, sample by sample.
    occlusions = json.loads(metadata[OCCLUSIONS_METADATA_KEY])
    assert set(occlusions) == {f"a/rf0>b/rf0@{float(time)}" for time in BEHIND_THE_WALL_S}
    assert occlusions["a/rf0>b/rf0@9.0"]["occluding_obstacle_ids"] == ["wall"]
    assert metadata[METHOD_METADATA_KEY] == BUILTIN


def test_a_moving_end_stands_where_the_engine_s_waypoint_mobility_puts_it(tmp_path: Path) -> None:
    """The place of a moving end at an instant is the engine's own, for the same mobility: so
    the trace follows the terminal to where the run will find it, on an open route and past its
    end, on a closed loop, and with a dwell at each corner."""
    routes = {
        "open": walk(waypoints_m=[[0.0, 0.0, 0.0], [40.0, 0.0, 0.0]], speed_mps=3.0),
        "closed": walk(
            waypoints_m=[[0.0, 0.0, 0.0], [60.0, 20.0, 0.0], [60.0, -20.0, 0.0]],
            speed_mps=4.0,
            closed_loop=True,
        ),
        "dwelling": walk(
            waypoints_m=[[0.0, 0.0, 0.0], [70.0, 10.0, 0.0], [70.0, -10.0, 0.0]],
            speed_mps=6.0,
            dwell_s=1.5,
        ),
    }
    for name, mobility in routes.items():
        _, table, _ = materialize(
            GeometryPropagationMaterializer(), walking_params(mobility), tmp_path / name
        )
        engine = engine_mobility(mobility)
        origin = np.asarray(WALK_START, dtype=np.float64)

        for time, loss in samples_of(table, "b"):
            where = engine.position_m(origin, time)
            assert loss == pytest.approx(loss_to(where), abs=1e-9), (name, time)


def test_an_end_that_walks_and_an_end_that_stands_are_traced_independently(tmp_path: Path) -> None:
    """Both ends of a link may move, each by its own route; a link beside them keeps one loss."""
    both = walking_params(
        walk(waypoints_m=[[0.0, 0.0, 0.0], [0.0, 40.0, 0.0]], speed_mps=2.0),
        links=[
            {
                **walking_params()["links"][0],
                "src_mobility": walk(
                    waypoints_m=[[0.0, 0.0, 0.0], [0.0, -20.0, 0.0]], speed_mps=1.0
                ),
            },
            params()["links"][1],  # a -> c: two ends that stand still
        ],
        obstacles=[WALL.model_dump(mode="json")],
    )

    _, table, _ = materialize(GeometryPropagationMaterializer(), both, tmp_path / "out")

    engine_source = engine_mobility(both["links"][0]["src_mobility"])
    engine_receiver = engine_mobility(both["links"][0]["dst_mobility"])
    for time, loss in samples_of(table, "b"):
        source = engine_source.position_m(np.asarray(AT_GROUND), time)
        receiver = engine_receiver.position_m(np.asarray(WALK_START), time)
        walked = cast(source, receiver, [WALL]).total_attenuation_db

        assert loss == pytest.approx(
            free_space_loss_db(float(np.linalg.norm(receiver - source))) + walked, abs=1e-9
        ), time
    assert [loss for _, loss in samples_of(table, "c")] == pytest.approx(
        [free_space_loss_db(60.0)] * len(WALK_TIMES), abs=1e-9
    )


def test_a_moving_end_whose_mobility_is_not_a_waypoint_route_is_refused(tmp_path: Path) -> None:
    """The trace follows a route and a speed, as ``mob.waypoints.v1`` names them: nothing else."""
    linear = {"type": "mob.linear.v1", "version": "1.0.0", "params": {"velocity_mps": [1.0, 0, 0]}}

    with pytest.raises(SchemaValidationError, match="mob.waypoints.v1"):
        materialize(GeometryPropagationMaterializer(), walking_params(linear), tmp_path / "out")
    # The schema refuses it before any tracer runs, as a scenario is compiled.
    from wsim.compiler.capability import validate_against_schema

    with pytest.raises(SchemaValidationError):
        validate_against_schema(
            walking_params(linear), geometry_propagation_manifest().config_schema, subject="params"
        )


# -- the Sionna RT adapter -------------------------------------------------------------------------


class FakeMeshParameters:
    """The mapping ``mitsuba.traverse`` returns for a mesh: written to, then committed."""

    def __init__(self, mesh: FakeMesh) -> None:
        self._mesh = mesh
        self._values: dict[str, Any] = {}

    def __setitem__(self, key: str, value: Any) -> None:
        self._values[key] = value

    def update(self) -> None:
        mesh = self._mesh
        positions = np.asarray(self._values["vertex_positions"], dtype=np.float32)
        faces = np.asarray(self._values["faces"])
        assert positions.size == 3 * mesh.vertex_count, "a position for each vertex, x, y and z"
        assert faces.size == 3 * mesh.face_count, "three vertices for each face"
        mesh.vertices = positions.reshape(-1, 3)
        mesh.faces = faces.reshape(-1, 3)


class FakeMesh:
    """A stand-in for a Mitsuba mesh: filled through the mapping ``traverse`` returns and closed
    by ``update``, with flat arrays, as Mitsuba's own meshes are built."""

    def __init__(self, name: str, vertex_count: int, face_count: int) -> None:
        self.name = name
        self.vertex_count = vertex_count
        self.face_count = face_count
        self.parameters = FakeMeshParameters(self)
        self.vertices = np.zeros((0, 3), dtype=np.float32)
        self.faces = np.zeros((0, 3), dtype=np.int64)


class FakeMitsuba(types.ModuleType):
    """A stand-in for ``mitsuba`` with the surface the adapter uses: a mesh, filled by hand."""

    def __init__(self) -> None:
        super().__init__("mitsuba")
        self.meshes: list[FakeMesh] = []

    def Mesh(
        self,
        name: str,
        vertex_count: int,
        face_count: int,
        *,
        has_vertex_normals: bool,
        has_vertex_texcoords: bool,
    ) -> FakeMesh:
        assert not has_vertex_normals, "a body's faces are flat: it has no vertex normals to give"
        mesh = FakeMesh(name, vertex_count, face_count)
        self.meshes.append(mesh)
        return mesh

    def traverse(self, mesh: FakeMesh) -> FakeMeshParameters:
        return mesh.parameters


#: The ITU-R P.2040 materials the stand-in knows, as the real Sionna RT knows them by name.
ITU_MATERIALS = ("concrete", "brick", "glass", "metal", "wood")


class FakeRadioMaterial:
    def __init__(self, name: str, itu_type: str) -> None:
        if itu_type not in ITU_MATERIALS:
            raise ValueError(f'Invalid ITU material type "{itu_type}"')
        self.name, self.itu_type = name, itu_type


class FakeSceneObject:
    def __init__(self, mi_mesh: FakeMesh, name: str, radio_material: FakeRadioMaterial) -> None:
        self.mi_mesh, self.name, self.radio_material = mi_mesh, name, radio_material


class FakeSionnaRt(types.ModuleType):
    """A stand-in for ``sionna.rt`` 2.2.1 with the surface the adapter uses.

    An empty ``Scene()`` takes a frequency, two antenna arrays and what is added to it: radio
    devices, or ``SceneObject``s over Mitsuba meshes. A name serves one thing in a scene. Every
    object needs a radio material, and one material may be shared. ``PathSolver`` is constructed
    with ``deterministic`` and called with exactly the keyword arguments the real solver takes.

    Its channel coefficients have the six axes Sionna RT gives them: receiver, receiver antenna,
    transmitter, transmitter antenna, path and time step. Each link gets paths of its own, of
    different strengths and two on the first link, so a trace comes out right only when the powers
    of a link's paths are summed over the path axis alone. ``cir`` takes the two keyword arguments
    Sionna RT takes and no others.
    """

    def __init__(
        self,
        error: Exception | None = None,
        powers: dict[tuple[int, int], list[float]]
        | Callable[[list[float], list[float]], list[float]]
        | None = None,
    ) -> None:
        super().__init__("sionna.rt")
        self.error = error
        #: Linear power of each path of each ``(receiver, transmitter)`` pair, given by the pair's
        #: indices, or by a callable from where its receiver and its transmitter stand.
        self.powers = powers
        self.scenes: list[dict[str, Any]] = []
        self.solvers: list[dict[str, Any]] = []
        outer = self

        class Placed:
            def __init__(self, name: str, position: Any, **_ignored: Any) -> None:
                self.name, self.position = name, list(position)

        class Scene:
            def __init__(self) -> None:
                self.frequency: Any = None
                self.tx_array: Any = None
                self.rx_array: Any = None
                self.record: dict[str, Any] = {
                    "transmitters": [],
                    "receivers": [],
                    "objects": [],
                    "materials": [],
                }

            def add(self, item: Any) -> None:
                for thing in item if isinstance(item, (list, tuple)) else [item]:
                    if isinstance(thing, Placed):
                        kind = "transmitters" if thing.name.startswith("tx-") else "receivers"
                        self.record[kind].append((thing.name, thing.position))
                    else:
                        assert isinstance(thing, FakeSceneObject), "only devices and objects"
                        self.record["objects"].append(thing)
                        if thing.radio_material not in self.record["materials"]:
                            self.record["materials"].append(thing.radio_material)
                named = [
                    entry[0]
                    for kind in ("transmitters", "receivers")
                    for entry in self.record[kind]
                ]
                named += [obj.name for obj in self.record["objects"]]
                named += [mat.name for mat in self.record["materials"]]
                assert len(named) == len(set(named)), "a name serves one thing in a scene"

        class Paths:
            """What the path solver returns: the channel impulse response of the scene."""

            def __init__(self, gains: Any) -> None:
                self._gains = gains

            def cir(
                self, *, normalize_delays: bool = True, out_type: str = "numpy"
            ) -> tuple[Any, Any]:
                if out_type != "numpy":
                    raise TypeError(f"cir() cannot write {out_type!r}")
                return self._gains, np.zeros_like(self._gains, dtype=np.float32)

        class PathSolver:
            #: The keyword arguments the real solver of sionna-rt 2.2.1 takes, and no others.
            OPTIONS = {
                "max_depth",
                "max_num_paths_per_src",
                "samples_per_src",
                "synthetic_array",
                "los",
                "specular_reflection",
                "diffuse_reflection",
                "refraction",
                "diffraction",
                "edge_diffraction",
                "diffraction_lit_region",
                "seed",
            }

            def __init__(self, deterministic: bool = False) -> None:
                self.deterministic = deterministic

            def __call__(self, scene: Scene, **options: Any) -> Any:
                unknown = set(options) - self.OPTIONS
                if unknown:
                    raise TypeError(
                        "PathSolver.__call__() got an unexpected keyword argument"
                        f" {sorted(unknown)[0]!r}"
                    )
                outer.solvers.append({"deterministic": self.deterministic, **options})
                outer.scenes.append({"frequency": scene.frequency, **scene.record})
                if outer.error is not None:
                    raise outer.error
                transmitters = len(scene.record["transmitters"])
                receivers = len(scene.record["receivers"])
                powers = outer.powers
                if callable(powers):
                    # A callable is told where the pair's two radios stand, which is what tells
                    # the pairs of one scene from those of another.
                    powers = {
                        (receiver, transmitter): powers(target, source)
                        for receiver, (_, target) in enumerate(scene.record["receivers"])
                        for transmitter, (_, source) in enumerate(scene.record["transmitters"])
                    }
                if powers is None:
                    powers = {
                        (receiver, transmitter): outer.default_paths(receiver)
                        for receiver in range(receivers)
                        for transmitter in range(transmitters)
                    }
                width = max((len(lines) for lines in powers.values()), default=1)
                # Sionna RT works in single precision: its coefficients come back as complex64.
                gains = np.zeros((receivers, 1, transmitters, 1, width, 1), dtype=np.complex64)
                for (receiver, transmitter), lines in powers.items():
                    for path, power in enumerate(lines):
                        gains[receiver, 0, transmitter, 0, path, 0] = math.sqrt(power) * np.exp(
                            0.3j * path
                        )
                return Paths(gains)

        self.Scene = Scene
        self.Transmitter = Placed
        self.Receiver = Placed
        self.SceneObject = FakeSceneObject
        self.ITURadioMaterial = FakeRadioMaterial
        self.PlanarArray = lambda **_ignored: "isotropic"
        self.PathSolver = PathSolver

    @staticmethod
    def default_paths(receiver: int) -> list[float]:
        """Two paths of different strength to the first receiver, two to the second, each pair
        adding up to a loss of its own."""
        if receiver == 0:
            whole = 10.0 ** (-(free_space_loss_db(100.0) + 2.0) / 10.0)
            return [0.7 * whole, 0.3 * whole]
        whole = 10.0 ** (-(free_space_loss_db(60.0) + 0.5) / 10.0)
        return [0.25 * whole, 0.75 * whole]


def install(monkeypatch: pytest.MonkeyPatch, fake: FakeSionnaRt) -> FakeMitsuba:
    """Put ``fake`` where the adapter imports ``sionna.rt`` from, with a Mitsuba beside it."""
    package = types.ModuleType("sionna")
    package.__path__ = []
    mitsuba = FakeMitsuba()
    monkeypatch.setitem(sys.modules, "sionna", package)
    monkeypatch.setitem(sys.modules, "sionna.rt", fake)
    monkeypatch.setitem(sys.modules, "mitsuba", mitsuba)
    return mitsuba


def test_sionna_rt_is_reported_available_exactly_when_it_is_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "sionna", None)
    absent = is_sionna_rt_available()

    install(monkeypatch, FakeSionnaRt())

    assert absent is False
    assert is_sionna_rt_available() is True


def test_without_sionna_rt_the_adapter_falls_back_to_the_built_in_ray_caster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(), tmp_path / "builtin"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), params(), tmp_path / "adapted"
    )

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY] == "sionna_rt_not_installed"
    assert adapted_table.to_pylist() == builtin_table.to_pylist()


def test_sionna_rt_is_left_alone_when_the_caller_switches_it_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSionnaRt()
    install(monkeypatch, fake)
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(), tmp_path / "builtin"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), params(use_sionna_rt=False), tmp_path / "adapted"
    )
    adapted_again, _, _ = materialize(
        SionnaRtMaterializer(), params(use_sionna_rt=False), tmp_path / "again"
    )

    assert fake.scenes == []
    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY] == "sionna_rt_disabled"
    assert adapted_table.to_pylist() == builtin_table.to_pylist()
    assert adapted.read_bytes() == adapted_again.read_bytes()  # the same fallback every time


def test_where_sionna_rt_is_to_be_had_the_adapter_delegates_the_tracing_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSionnaRt()
    install(monkeypatch, fake)
    _, table, metadata = materialize(SionnaRtMaterializer(), params(), tmp_path / "adapted")

    assert metadata[METHOD_METADATA_KEY] == "sionna_rt"
    assert FALLBACK_REASON_KEY not in metadata
    # Each link carries its own loss, the sum of the powers of its paths: not a loss of another
    # link, and not a power summed over antennas or over links. Sionna RT's single-precision
    # coefficients lose nothing of that on the way.
    assert losses_of(table, "b") == pytest.approx([free_space_loss_db(100.0) + 2.0] * 2, abs=1e-6)
    assert losses_of(table, "c") == pytest.approx([free_space_loss_db(60.0) + 0.5] * 2, abs=1e-6)
    assert {row["sample_source"] for row in table.to_pylist()} == {"model"}
    (scene,) = fake.scenes
    assert scene["frequency"] == FREQUENCY_HZ
    assert scene["transmitters"] == [("tx-0", list(AT_GROUND))]  # one position serves both links
    assert scene["receivers"] == [("rx-0", list(FAR_END)), ("rx-1", [0.0, 60.0, 1.5])]


def test_the_venue_s_bodies_reach_sionna_rt_as_closed_objects_of_their_own_material(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The adapter speaks the interface of sionna-rt 2.2.1: there is no ``rt.Mesh`` and no
    ``empty_scene``; a body is a Mitsuba mesh carrying a radio material, added to a ``Scene``."""
    column = VenueObstacle(
        obstacle_id="column",
        shape="cylinder",
        position_m=(50.0, 30.0, 6.0),
        size_m=(2.0, 2.0, 12.0),
        material="metal",
    )
    fake = FakeSionnaRt()
    mitsuba = install(monkeypatch, fake)
    materialize(SionnaRtMaterializer(), params(obstacles=(HALL, TOWER, column)), tmp_path / "a")

    (scene,) = fake.scenes
    objects = scene["objects"]
    assert [obj.name for obj in objects] == ["obstacle-0", "obstacle-1", "obstacle-2"]
    for obj, body in zip(objects, (HALL, TOWER, column), strict=True):
        vertices, faces = mesh_geometry(body)
        assert obj.mi_mesh.vertex_count == len(vertices)
        assert obj.mi_mesh.face_count == len(faces)
        # The geometry is the venue's own, in the single precision Sionna RT works in.
        assert obj.mi_mesh.vertices.tolist() == np.asarray(vertices, dtype=np.float32).tolist()
        assert obj.mi_mesh.faces.tolist() == faces.tolist()
    assert mitsuba.meshes == [obj.mi_mesh for obj in objects]
    # Every object is of the material it names, and the two bodies of one material share it.
    assert [obj.radio_material.itu_type for obj in objects] == ["concrete", "concrete", "metal"]
    assert objects[0].radio_material is objects[1].radio_material
    assert [material.name for material in scene["materials"]] == ["mat-concrete", "mat-metal"]


def test_a_body_named_twice_is_one_body_for_sionna_rt_as_it_is_for_the_built_in_caster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSionnaRt()
    install(monkeypatch, fake)
    materialize(SionnaRtMaterializer(), params(obstacles=(HALL, TOWER, HALL)), tmp_path / "a")

    (scene,) = fake.scenes
    # Two meshes in one place would trace as two walls; the built-in caster crosses the body once.
    assert [obj.name for obj in scene["objects"]] == ["obstacle-0", "obstacle-1"]


def test_sionna_rt_is_asked_for_a_deterministic_trace_of_the_interactions_the_parameters_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeSionnaRt()
    install(monkeypatch, fake)
    materialize(
        SionnaRtMaterializer(),
        params(sionna_max_depth=3, sionna_reflection=True, sionna_diffraction=False),
        tmp_path / "asked",
    )
    materialize(SionnaRtMaterializer(), params(), tmp_path / "default")

    depth, reflection = fake.solvers
    # The solver's default mode does not repeat a trace even with a fixed seed; this one must.
    assert [solver["deterministic"] for solver in fake.solvers] == [True, True]
    assert (depth["max_depth"], depth["specular_reflection"], depth["diffraction"]) == (
        3,
        True,
        False,
    )
    assert (reflection["max_depth"], reflection["specular_reflection"]) == (1, False)
    assert reflection["diffraction"] is True
    for solver in fake.solvers:
        assert solver["los"] is True  # a link is traced from its line of sight
        assert solver["diffuse_reflection"] is False  # no scattered paths are invented
        assert solver["seed"] == 42  # one seed, so one scene is one trace


def test_a_body_whose_material_sionna_rt_does_not_know_sends_the_trace_to_the_built_in_caster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nothing is substituted for a material: the trace says which body stopped Sionna RT."""
    mast = TOWER.model_copy(update={"obstacle_id": "mast", "material": "steel"})
    install(monkeypatch, FakeSionnaRt())
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(obstacles=(HALL, mast)), tmp_path / "builtin"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), params(obstacles=(HALL, mast)), tmp_path / "adapted"
    )

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY].startswith("sionna_rt_error")
    assert "mast" in metadata[FALLBACK_REASON_KEY]
    assert "steel" in metadata[FALLBACK_REASON_KEY]
    assert adapted_table.to_pylist() == builtin_table.to_pylist()
    del builtin


def test_a_host_where_sionna_rt_is_installed_but_cannot_start_falls_back_and_quotes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Sionna RT is installed, and its back end cannot start on this host, as on a machine with
    neither a GPU nor the LLVM library Dr.Jit needs: its import fails. The trace is then the
    built-in caster's, and its reason quotes what the back end said."""
    installed = tmp_path / "site-packages"
    installed.mkdir()
    (installed / "rt.py").write_text(
        "raise ImportError('jit_init_thread_state(): the LLVM backend is inactive because the LLVM"
        ' shared library ("libLLVM.so") could not be found!\')\n',
        encoding="utf-8",
    )
    package = types.ModuleType("sionna")
    # A package whose only content is sionna/rt.py, which refuses to be imported.
    spec = importlib.machinery.ModuleSpec("sionna", loader=None, is_package=True)
    spec.submodule_search_locations = [str(installed)]
    package.__path__ = [str(installed)]
    package.__spec__ = spec
    monkeypatch.setitem(sys.modules, "sionna", package)
    monkeypatch.delitem(sys.modules, "sionna.rt", raising=False)

    assert is_sionna_rt_available()  # installed, as far as a probe that does not import it can say
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(), tmp_path / "builtin"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), params(), tmp_path / "adapted"
    )

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY] == (
        "sionna_rt_error: ImportError: jit_init_thread_state(): the LLVM backend is inactive"
        ' because the LLVM shared library ("libLLVM.so") could not be found!'
    )
    assert adapted_table.to_pylist() == builtin_table.to_pylist()
    del builtin


def test_a_link_sionna_rt_finds_no_path_for_sends_the_whole_trace_to_the_built_in_caster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No path at all is no loss a trace can hold. Rather than invent one, the trace is the
    built-in caster's and says why."""
    install(monkeypatch, FakeSionnaRt(powers={(0, 0): [], (1, 0): [1e-9]}))
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(), tmp_path / "b"
    )
    adapted, adapted_table, metadata = materialize(SionnaRtMaterializer(), params(), tmp_path / "a")

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY].startswith("sionna_rt_no_path")
    assert "a" in metadata[FALLBACK_REASON_KEY] and "b" in metadata[FALLBACK_REASON_KEY]
    assert adapted_table.to_pylist() == builtin_table.to_pylist()
    del builtin


def test_when_sionna_rt_cannot_run_the_adapter_falls_back_and_says_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install(monkeypatch, FakeSionnaRt(error=RuntimeError("no GPU")))
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), params(), tmp_path / "builtin"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), params(), tmp_path / "adapted"
    )

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY].startswith("sionna_rt_error")
    assert "no GPU" in metadata[FALLBACK_REASON_KEY]
    assert adapted_table.to_pylist() == builtin_table.to_pylist()


def test_the_adapters_manifest_declares_the_same_artifact_as_the_built_in_caster() -> None:
    manifest, builtin = sionna_rt_manifest(), geometry_propagation_manifest()

    assert manifest.plugin_id == "plugins_examples.sionna_rt_channel"
    assert manifest.version == "1.1.0"  # the built-in caster's: its schema is this adapter's
    assert manifest.kind is PluginKind.MATERIALIZED_MODEL
    assert manifest.produces_ir_kind is builtin.produces_ir_kind
    assert manifest.entrypoint == "plugins_examples.sionna_rt_adapter:SionnaRtMaterializer"


# -- the Sionna RT adapter and a link whose end moves ---------------------------------------------


def test_a_moving_end_falls_back_on_the_built_in_caster_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without Sionna RT a link whose end walks is traced by the built-in caster, and the trace
    says so and why."""
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
    builtin, builtin_table, _ = materialize(
        GeometryPropagationMaterializer(), walking_params(), tmp_path / "b"
    )
    adapted, adapted_table, metadata = materialize(
        SionnaRtMaterializer(), walking_params(), tmp_path / "a"
    )

    assert metadata[METHOD_METADATA_KEY] == BUILTIN
    assert metadata[FALLBACK_REASON_KEY] == "sionna_rt_not_installed"
    assert adapted_table.to_pylist() == builtin_table.to_pylist()
    del builtin


def test_where_sionna_rt_traces_a_moving_end_it_is_asked_for_the_place_of_every_sample(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The path solver is asked once at each sample time, for a receiver wherever the end stands
    then, and the loss written at each sample is Sionna RT's channel between the ends as they stand
    then."""

    # Each scene holds one transmitter and one receiver: a pair's channel is given its loss by
    # where the receiver stands, a hundred decibels and the number of the second of its sample
    # time, so a loss written at the wrong sample shows.
    def paths_of(receiver: list[float], transmitter: list[float]) -> list[float]:
        second = (receiver[1] - WALK_START[1]) / 4.0
        return [10.0 ** (-(100.0 + second) / 10.0)]

    fake = FakeSionnaRt(powers=paths_of)
    install(monkeypatch, fake)
    _, table, metadata = materialize(SionnaRtMaterializer(), walking_params(), tmp_path / "a")

    assert metadata[METHOD_METADATA_KEY] == "sionna_rt"
    assert FALLBACK_REASON_KEY not in metadata
    # Sionna RT's coefficients come back in single precision, so the losses do too.
    samples = samples_of(table, "b")
    assert [time for time, _ in samples] == WALK_TIMES
    assert [loss for _, loss in samples] == pytest.approx(
        [100.0 + time for time in WALK_TIMES], abs=1e-5
    )
    # One call of the solver a sample time, and in each scene that time's radios alone: the end
    # that stands still, and the walking end where it stands then.
    assert len(fake.scenes) == len(WALK_TIMES)
    for scene, time in zip(fake.scenes, WALK_TIMES, strict=True):
        assert scene["transmitters"] == [("tx-0", list(AT_GROUND))]  # the end that stands still
        assert scene["receivers"] == [
            ("rx-0", [WALK_START[0], WALK_START[1] + 4.0 * time, WALK_START[2]])
        ]
