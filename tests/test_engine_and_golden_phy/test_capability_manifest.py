"""The reference engine exports a manifest that is schema-valid and compiles real scenarios."""

from __future__ import annotations

import json
from collections.abc import Callable

import jsonschema
import pytest

from wsim.compiler import compile_scenario, load_preset_file, validate_against_schema
from wsim.contracts import (
    ApplyBoundary,
    DirtyGraphKind,
    KnobTargetLevel,
    MaterializedIrKind,
    PrimitiveCategory,
    ScenarioSpec,
)
from wsim.engine_ref import reference_capability_manifest

from .support import (
    PRESETS_DIR,
    REPO_ROOT,
    ScenarioBuilder,
    exercising_primitive,
    official_plugins,
    official_presets,
    trace_asset,
)

SCHEMA_PATH = REPO_ROOT / "schemas" / "engine_capability_manifest.schema.json"

CORE_PRIMITIVES = {
    "mac.tdma.v1": PrimitiveCategory.MAC,
    "mac.csma.v1": PrimitiveCategory.MAC,
    "mac.tx_only.v1": PrimitiveCategory.MAC,
    "prop.log_distance.v1": PrimitiveCategory.CHANNEL,
    "prop.free_space.v1": PrimitiveCategory.CHANNEL,
    "prop.passthrough.v1": PrimitiveCategory.CHANNEL,
    "ant.isotropic.v1": PrimitiveCategory.ANTENNA,
    "ant.directional.v1": PrimitiveCategory.ANTENNA,
    "mob.static.v1": PrimitiveCategory.MOBILITY,
    "mob.linear.v1": PrimitiveCategory.MOBILITY,
    "traffic.cbr.v1": PrimitiveCategory.TRAFFIC,
    "traffic.poisson.v1": PrimitiveCategory.TRAFFIC,
    "jammer.barrage.v1": PrimitiveCategory.JAMMER,
    "jammer.pulsed.v1": PrimitiveCategory.JAMMER,
    "fault.node_outage.v1": PrimitiveCategory.FAULT,
    "fault.link_outage.v1": PrimitiveCategory.FAULT,
}

EXPECTED_KNOBS = {
    "radio.center_freq_hz": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "radio.tx_power_dbm": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "radio.mcs": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.NONE,),
    ),
    "antenna.pointing_az_deg": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        (DirtyGraphKind.INTERFERENCE_GRAPH,),
    ),
    "tdma.slot_table": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
    ),
    "routing.next_hop": (
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        (DirtyGraphKind.LOGICAL_GRAPH,),
    ),
}


def test_manifest_conforms_to_the_frozen_engine_capability_schema() -> None:
    manifest = reference_capability_manifest()

    jsonschema.validate(
        manifest.model_dump(mode="json"), json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    )


def test_manifest_declares_every_core_primitive_and_all_four_ir_readers() -> None:
    manifest = reference_capability_manifest()

    declared = {primitive.primitive_id: primitive.category for primitive in manifest.primitives}

    assert {name: category for name, category in declared.items() if name in CORE_PRIMITIVES} == (
        CORE_PRIMITIVES
    )
    assert manifest.supported_ir_versions == {kind: "1.0" for kind in MaterializedIrKind}


def test_manifest_is_a_pure_function_of_the_engine_build() -> None:
    first = reference_capability_manifest()

    assert reference_capability_manifest() == first


@pytest.mark.parametrize("knob_id", sorted(EXPECTED_KNOBS))
def test_writable_knobs_declare_accurate_boundary_and_dirty_graphs(knob_id: str) -> None:
    knobs = {knob.knob_id: knob for knob in reference_capability_manifest().knobs}

    level, boundary, dirty = EXPECTED_KNOBS[knob_id]

    assert knobs[knob_id].target_level is level
    assert knobs[knob_id].apply_boundary is boundary
    assert knobs[knob_id].dirty_graphs == dirty


def test_primitives_without_required_params_accept_the_empty_params_of_official_presets() -> None:
    for primitive in reference_capability_manifest().primitives:
        schema = primitive.params_json_schema

        assert schema["type"] == "object", primitive.primitive_id
        assert schema["additionalProperties"] is False, primitive.primitive_id
        needs_params = primitive.primitive_id in {
            "prop.log_distance.v1",
            "mob.linear.v1",
            "traffic.cbr.v1",
            "traffic.poisson.v1",
            "jammer.pulsed.v1",
            # The opt-in primitives of the M4 pure modules that are nothing without what they read
            # (M4-T05): a digital elevation model without its grid, and a profile of an
            # electronic-warfare jammer without the kind of jammer it is and what that kind reads.
            "prop.terrain_dem.v1",
            "interf.ew_profile.v1",
        }
        assert bool(schema["required"]) is needs_params, primitive.primitive_id
        if not needs_params:
            validate_against_schema({}, schema, subject=f"params of {primitive.primitive_id}")
        with pytest.raises(Exception, match="failed JSON Schema validation"):
            validate_against_schema({"__unknown__": 1}, schema, subject=primitive.primitive_id)


@pytest.mark.parametrize("primitive_id", sorted(CORE_PRIMITIVES))
def test_every_core_primitive_compiles_through_seam_s1(primitive_id: str) -> None:
    build: Callable[[], ScenarioSpec] = exercising_primitive(primitive_id)

    spec = build()
    asset = trace_asset()
    assets = (
        {(asset.asset_id, asset.version): asset}
        if any(b.asset_id == asset.asset_id for b in spec.data_bindings)
        else None
    )

    plan = compile_scenario(spec, reference_capability_manifest(), assets=assets)

    referenced = {slot.type for slot in ScenarioBuilder.model_slots(plan.expanded_scenario)}

    assert primitive_id in referenced
    assert referenced <= CORE_PRIMITIVES.keys()


def official_preset_scenarios() -> dict[str, Callable[[], ScenarioSpec]]:
    """One referencing scenario per official bundle, supplying what the bundle leaves out."""
    builders: dict[str, Callable[[], ScenarioSpec]] = {}

    def backbone() -> ScenarioSpec:
        builder = ScenarioBuilder("official-backbone", duration_s=1.0).with_propagation(
            "prop.log_distance.v1", exponent=3.0
        )
        builder.with_node("t0", "terminal").with_node("r0", "relay", "alpha", "core")
        builder.with_node("g0", "gateway", "core")
        builder.with_link("t0", "rf0", "r0", "rf0").with_link("r0", "rf1", "g0", "rf0")
        builder.with_preset(load_preset_file(PRESETS_DIR / "tdma_backbone.yaml"))
        return builder.build()

    def measured() -> ScenarioSpec:
        builder = ScenarioBuilder("official-measured", duration_s=1.0).with_propagation(
            "prop.passthrough.v1"
        )
        builder.with_node("a", "measured-terminal").with_node("b", "measured-terminal")
        builder.with_link("a", "rf0", "b", "rf0")
        builder.with_trace_binding(trace_asset(), ("a", "b"))
        builder.with_preset(load_preset_file(PRESETS_DIR / "measured_link_replay.yaml"))
        return builder.build()

    def red_blue() -> ScenarioSpec:
        builder = ScenarioBuilder("official-red-blue", duration_s=1.0).with_propagation(
            "prop.log_distance.v1", exponent=3.0
        )
        builder.with_node("b0", "blue-terminal").with_node("b1", "blue-terminal")
        builder.with_node("red", "red-jammer", "red")
        builder.with_link("b0", "rf0", "b1", "rf0")
        builder.with_jammer("red-barrage", "red", waveform="jammer.barrage.v1")
        builder.with_preset(load_preset_file(PRESETS_DIR / "red_blue_jamming.json"))
        return builder.build()

    builders["wsim.tdma-backbone"] = backbone
    builders["wsim.measured-link-replay"] = measured
    builders["wsim.red-blue-jamming"] = red_blue
    return builders


@pytest.mark.parametrize("preset_id", sorted(official_preset_scenarios()))
def test_official_presets_compile_against_the_reference_manifest(preset_id: str) -> None:
    preset = next(p for p in official_presets() if p.preset_id == preset_id)
    manifest = reference_capability_manifest()
    asset = trace_asset()

    plan = compile_scenario(
        official_preset_scenarios()[preset_id](),
        manifest,
        presets={(preset.preset_id, preset.version): preset},
        plugins=official_plugins(),
        assets=({(asset.asset_id, asset.version): asset} if "measured" in preset_id else None),
    )

    assert plan.engine_capability_api == manifest.engine_capability_api
    assert set(plan.scoped_knob_owners.values()) <= {
        binding.instance_id for binding in plan.expanded_scenario.plugin_bindings.values()
    }


def test_observables_cover_the_state_a_sensing_policy_reads() -> None:
    manifest = reference_capability_manifest()

    assert {"sinr_db", "interference_dbm", "queue_depth"} <= set(manifest.observables)
    assert {"sinr_db", "interference_dbm", "queue_depth", "packet_error_ratio"} <= set(
        manifest.observables
    )
    validate_against_schema(
        1.5, manifest.observables["sinr_db"], subject="sinr_db observable sample"
    )
    with pytest.raises(Exception, match="failed JSON Schema validation"):
        validate_against_schema(
            -1, manifest.observables["queue_depth"], subject="queue_depth observable sample"
        )
