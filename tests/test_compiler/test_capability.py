"""Engine capability decoupling: plugin SemVer ranges and capability subsets (Seam S1)."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ApplyBoundary,
    BuildPlan,
    CapabilityMismatchError,
    ControlKnobSpec,
    DirtyGraphKind,
    EngineCapabilityManifest,
    KnobTargetLevel,
    PluginManifest,
    PrimitiveCategory,
    PrimitiveSchema,
)

from .support import (
    POWER_PLUGIN_ID,
    TX_POWER_KNOB,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    physical_scenario,
    with_bindings,
)

NEW_PRIMITIVE = PrimitiveSchema(
    primitive_id="mac.new_ofdm.v2",
    category=PrimitiveCategory.MAC,
    version="1.0.0",
    params_json_schema={"type": "object"},
)
NEW_KNOB = ControlKnobSpec(
    knob_id="radio.beam_index",
    target_level=KnobTargetLevel.INTERFACE,
    apply_boundary=ApplyBoundary.NEXT_FRAME_BOUNDARY,
    dirty_graphs=(DirtyGraphKind.INTERFERENCE_GRAPH,),
)


def compatible_plugin() -> PluginManifest:
    """A plugin bound to the ``>=1.0.0,<2.0.0`` capability API and three required capabilities."""
    return control_manifest(
        POWER_PLUGIN_ID,
        stage="spectrum_control",
        engine_capability_api=">=1.0.0,<2.0.0",
        requires_primitives=("mac.tdma.v1",),
        requires_observables=("sinr_db",),
        requires_knobs=(TX_POWER_KNOB,),
        writes_knobs=(TX_POWER_KNOB,),
    )


def compile_with(plugin: PluginManifest, capability: EngineCapabilityManifest) -> BuildPlan:
    spec = with_bindings(physical_scenario(), control_binding("power_control", POWER_PLUGIN_ID))
    return compile_scenario(spec, capability, plugins={(POWER_PLUGIN_ID, "1.0.0"): plugin})


@pytest.mark.parametrize("engine_api", ["1.0.0", "1.2.0"])
def test_plugin_passes_on_every_compatible_engine_minor_without_edits(engine_api: str) -> None:
    # A non-breaking engine upgrade adds a primitive and a knob the plugin has never heard of.
    capability = engine_manifest(
        api=engine_api, extra_primitives=(NEW_PRIMITIVE,), extra_knobs=(NEW_KNOB,)
    )

    plan = compile_with(compatible_plugin(), capability)

    assert plan.engine_capability_api == engine_api


@pytest.mark.parametrize("engine_api", ["2.0.0", "0.9.0"])
def test_plugin_fails_fast_when_the_engine_api_is_outside_its_range(engine_api: str) -> None:
    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_with(compatible_plugin(), engine_manifest(api=engine_api))

    error = assert_error(exc_info, "CAPABILITY_MISMATCH", 422)
    assert error.details["required_range"] == ">=1.0.0,<2.0.0"
    assert error.details["engine_capability_api"] == engine_api
    assert error.details["plugin_id"] == POWER_PLUGIN_ID


@pytest.mark.parametrize(
    ("missing", "required", "details_key"),
    [
        ("mac.tdma.v1", "requires_primitives", "missing_primitives"),
        ("sinr_db", "requires_observables", "missing_observables"),
        (TX_POWER_KNOB, "requires_knobs", "missing_knobs"),
    ],
    ids=["primitive", "observable", "knob"],
)
def test_plugin_fails_fast_when_a_required_capability_is_missing(
    missing: str, required: str, details_key: str
) -> None:
    requires: dict[str, Any] = {required: (missing,)}
    plugin = control_manifest(POWER_PLUGIN_ID, stage="spectrum_control", **requires)

    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_with(plugin, engine_manifest(without=(missing,)))

    error = assert_error(exc_info, "CAPABILITY_MISMATCH", 422)
    assert missing in error.message
    assert error.details[details_key] == [missing]


def test_plugin_writing_a_knob_the_engine_does_not_expose_is_rejected() -> None:
    plugin = control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=("radio.nonexistent",)
    )

    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_with(plugin, engine_manifest())

    assert "radio.nonexistent" in assert_error(exc_info, "CAPABILITY_MISMATCH", 422).message


@pytest.mark.parametrize(
    ("plugin_range", "engine_api"),
    [("^1.0", "1.0.0"), (">=1.0.0,<2.0.0", "not-a-version")],
    ids=["malformed-plugin-range", "malformed-engine-version"],
)
def test_unparseable_version_strings_are_capability_mismatches(
    plugin_range: str, engine_api: str
) -> None:
    plugin = control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", engine_capability_api=plugin_range
    )

    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_with(plugin, engine_manifest(api=engine_api))

    assert_error(exc_info, "CAPABILITY_MISMATCH", 422)


def test_conflicting_duplicate_primitive_declarations_in_the_engine_are_rejected() -> None:
    base = engine_manifest()
    shadowed = PrimitiveSchema(
        primitive_id="mac.tdma.v1",
        category=PrimitiveCategory.PHY,
        version="1.0.0",
        params_json_schema={"type": "object"},
    )
    capability = base.model_copy(update={"primitives": (*base.primitives, shadowed)})

    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_with(compatible_plugin(), capability)

    assert "mac.tdma.v1" in assert_error(exc_info, "CAPABILITY_MISMATCH", 422).message
