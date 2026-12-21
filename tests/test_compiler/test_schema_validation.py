"""JSON Schema validation of model-slot and plugin-binding parameters (Seam S1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    CapabilityMismatchError,
    ScenarioSpec,
    SchemaValidationError,
)

from .support import (
    POWER_PLUGIN_ID,
    TX_POWER_KNOB,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    model,
    physical_scenario,
    with_bindings,
)


def _break_propagation(spec: ScenarioSpec, **params: Any) -> ScenarioSpec:
    propagation = model("prop.log_distance.v1", **params)
    return spec.model_copy(
        update={"environment": spec.environment.model_copy(update={"propagation": propagation})}
    )


def _break_first_flow_model(spec: ScenarioSpec, model_ref: Any) -> ScenarioSpec:
    flows = dict(spec.traffic_flows)
    flow_id = next(iter(sorted(flows)))
    flows[flow_id] = flows[flow_id].model_copy(update={"model": model_ref})
    return spec.model_copy(update={"traffic_flows": flows})


POWER_CONTROL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"step_db": {"type": "number", "minimum": 0.0, "maximum": 3.0}},
    "required": ["step_db"],
    "additionalProperties": False,
}


@pytest.mark.parametrize(
    ("break_spec", "offending", "where"),
    [
        (
            lambda spec: _break_propagation(spec, exponent=9.0),
            "exponent",
            "environment.propagation",
        ),
        (
            lambda spec: _break_propagation(spec, exponent=3.0, fading="rayleigh"),
            "fading",
            "environment.propagation",
        ),
        (
            lambda spec: _break_first_flow_model(spec, model("traffic.cbr.v1")),
            "rate_pps",
            "traffic_flows['flow-00'].model",
        ),
    ],
    ids=["out-of-range", "unknown-property", "missing-required"],
)
def test_primitive_params_violating_their_schema_are_rejected(
    break_spec: Callable[[ScenarioSpec], ScenarioSpec], offending: str, where: str
) -> None:
    # Without compile-time validation a synthetic fading term or a missing rate would silently
    # reach the engine with default or garbage physics.
    with pytest.raises(SchemaValidationError) as exc_info:
        compile_scenario(break_spec(physical_scenario()), engine_manifest())

    error = assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)
    assert where in error.message
    assert offending in error.message
    assert error.details["where"] == where


def test_invalid_plugin_binding_params_are_rejected_against_the_plugin_config_schema() -> None:
    manifest = control_manifest(
        POWER_PLUGIN_ID,
        stage="spectrum_control",
        writes_knobs=(TX_POWER_KNOB,),
        config_schema=POWER_CONTROL_SCHEMA,
    )
    binding = control_binding("power_control", POWER_PLUGIN_ID, params={"step_db": 10.0})

    with pytest.raises(SchemaValidationError) as exc_info:
        compile_scenario(
            with_bindings(physical_scenario(), binding),
            engine_manifest(),
            plugins={(POWER_PLUGIN_ID, "1.0.0"): manifest},
        )

    error = assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)
    assert "power_control" in error.message
    assert "step_db" in error.message


def test_params_inside_their_schemas_compile_and_reach_the_expanded_scenario() -> None:
    manifest = control_manifest(
        POWER_PLUGIN_ID,
        stage="spectrum_control",
        writes_knobs=(TX_POWER_KNOB,),
        config_schema=POWER_CONTROL_SCHEMA,
    )
    binding = control_binding("power_control", POWER_PLUGIN_ID, params={"step_db": 1.5})

    plan = compile_scenario(
        with_bindings(physical_scenario(), binding),
        engine_manifest(),
        plugins={(POWER_PLUGIN_ID, "1.0.0"): manifest},
    )

    assert plan.expanded_scenario.plugin_bindings["power_control"].params == {"step_db": 1.5}
    assert plan.expanded_scenario.environment.propagation.params == {"exponent": 3.0}


@pytest.mark.parametrize(
    "model_ref",
    [
        model("prop.rician_fading.v1"),
        model("prop.log_distance.v1").model_copy(update={"version": "9.9.9"}),
    ],
    ids=["unknown-type", "unknown-version"],
)
def test_model_slot_the_engine_cannot_serve_is_a_capability_mismatch(model_ref: Any) -> None:
    # A model slot must resolve to an engine primitive the target engine actually exports.
    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_scenario(_break_propagation_spec(model_ref), engine_manifest())

    error = assert_error(exc_info, "CAPABILITY_MISMATCH", 422)
    assert error.details["where"] == "environment.propagation"
    assert error.details["model_type"] == model_ref.type


def _break_propagation_spec(model_ref: Any) -> ScenarioSpec:
    base = physical_scenario()
    return base.model_copy(
        update={"environment": base.environment.model_copy(update={"propagation": model_ref})}
    )
