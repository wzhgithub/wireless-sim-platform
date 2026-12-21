"""Open Control Stage DAG: deterministic topological order and cycle rejection (Seam S1)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from wsim.compiler import DEFAULT_CONTROL_BACKBONE, compile_scenario, resolve_control_dag
from wsim.contracts import (
    BuildPlan,
    PluginBinding,
    PluginManifest,
    SemanticValidationError,
    StageCycleError,
    StagePlacement,
)

from .support import (
    BACKBONE_PRESET_ID,
    BACKBONE_PRESET_VERSION,
    assert_error,
    backbone_preset,
    control_binding,
    control_manifest,
    engine_manifest,
    happy_plugins,
    happy_scenario,
    with_bindings,
)

AMC_PLUGIN_ID = "amc.power_loop"
BACKBONE = ["sensing", "spectrum_control", "resource_schedule", "routing"]


def compile_staged(*bindings: PluginBinding, manifests: Sequence[PluginManifest] = ()) -> BuildPlan:
    """Compile the happy scenario with additional control bindings and their manifests."""
    plugins = {
        **happy_plugins(),
        **{(manifest.plugin_id, manifest.version): manifest for manifest in manifests},
    }
    spec = with_bindings(happy_scenario(), *bindings)
    presets = {(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()}
    return compile_scenario(spec, engine_manifest(), presets=presets, plugins=plugins)


def amc(stage_name: str = "amc_power", **constraints: tuple[str, ...]) -> PluginManifest:
    """A control plugin placed in ``stage_name``; it writes nothing, so copies never conflict."""
    placement = StagePlacement(stage_name=stage_name, **constraints)
    return control_manifest(AMC_PLUGIN_ID, placement=placement)


def placed(plugin_id: str, stage_name: str, **constraints: tuple[str, ...]) -> PluginManifest:
    placement = StagePlacement(stage_name=stage_name, **constraints)
    return control_manifest(plugin_id, placement=placement)


def stage_names(plan: BuildPlan) -> list[str]:
    return [slot.stage_name for slot in plan.control_dag]


# --------------------------------------------------------------------------
# Public seam: resolve_control_dag
# --------------------------------------------------------------------------


def test_resolve_control_dag_returns_the_canonical_backbone_without_placements() -> None:
    assert BACKBONE == ["sensing", "spectrum_control", "resource_schedule", "routing"]

    assert resolve_control_dag() == DEFAULT_CONTROL_BACKBONE


def test_resolve_control_dag_breaks_ties_lexicographically() -> None:
    placement = StagePlacement(
        stage_name="amc_power", after=("sensing",), before=("resource_schedule",)
    )

    order = resolve_control_dag([placement])

    # Valid (sensing < amc_power < resource_schedule) and deterministic (smaller name first).
    assert order == ("sensing", "amc_power", "spectrum_control", "resource_schedule", "routing")


def test_resolve_control_dag_honours_every_before_and_after_constraint() -> None:
    order = resolve_control_dag(
        [
            StagePlacement(stage_name="trajectory", after=("routing",)),
            StagePlacement(stage_name="beam", after=("sensing",), before=("trajectory",)),
        ]
    )

    assert order.index("sensing") < order.index("beam") < order.index("trajectory")
    assert order.index("routing") < order.index("trajectory")
    assert set(order) == {*BACKBONE, "beam", "trajectory"}


def test_resolve_control_dag_does_not_depend_on_declaration_order() -> None:
    placements = [
        StagePlacement(stage_name="amc_power", after=("sensing",), before=("spectrum_control",)),
        StagePlacement(stage_name="beam", after=("amc_power",), before=("resource_schedule",)),
    ]

    assert resolve_control_dag(placements) == resolve_control_dag(reversed(placements))


def test_resolve_control_dag_rejects_a_cycle() -> None:
    placements = [
        StagePlacement(stage_name="power_loop", after=("beam_steering",)),
        StagePlacement(stage_name="beam_steering", after=("power_loop",)),
    ]

    with pytest.raises(StageCycleError) as exc_info:
        resolve_control_dag(placements)

    error = assert_error(exc_info, "STAGE_DAG_CYCLE", 422)
    assert set(error.details["stages"]) == {"power_loop", "beam_steering"}


# --------------------------------------------------------------------------
# Through Seam S1
# --------------------------------------------------------------------------


def test_custom_stage_compiles_between_its_neighbors() -> None:
    plan = compile_staged(
        control_binding("amc", AMC_PLUGIN_ID),
        manifests=(amc(after=("sensing",), before=("resource_schedule",)),),
    )

    assert stage_names(plan) == [
        "sensing",
        "amc_power",
        "spectrum_control",
        "resource_schedule",
        "routing",
    ]
    slots = {slot.stage_name: slot.instance_ids for slot in plan.control_dag}
    assert slots["amc_power"] == ("amc",)
    assert slots["sensing"] == ("sensing",)


def test_instances_sharing_a_stage_are_ordered_by_instance_id() -> None:
    manifest = amc(after=("sensing",))

    plan = compile_staged(
        control_binding("zeta", AMC_PLUGIN_ID),
        control_binding("alpha", AMC_PLUGIN_ID),
        manifests=(manifest,),
    )

    slot = next(slot for slot in plan.control_dag if slot.stage_name == "amc_power")
    assert slot.instance_ids == ("alpha", "zeta")


def test_a_stage_may_be_constrained_by_a_stage_another_plugin_declares() -> None:
    beam = control_manifest(
        "beam.steering", placement=StagePlacement(stage_name="beam_steering", after=("sensing",))
    )
    dependent = amc(after=("beam_steering",))

    plan = compile_staged(
        control_binding("beam", "beam.steering"),
        control_binding("amc", AMC_PLUGIN_ID),
        manifests=(beam, dependent),
    )

    names = stage_names(plan)
    assert names.index("sensing") < names.index("beam_steering") < names.index("amc_power")


def test_cyclic_stage_placement_is_rejected() -> None:
    power_loop = placed("power.loop", "power_loop", after=("beam_steering",))
    beam_steering = placed("beam.steering", "beam_steering", after=("power_loop",))

    with pytest.raises(StageCycleError) as exc_info:
        compile_staged(
            control_binding("power", "power.loop"),
            control_binding("beam", "beam.steering"),
            manifests=(power_loop, beam_steering),
        )

    error = assert_error(exc_info, "STAGE_DAG_CYCLE", 422)
    assert set(error.details["stages"]) == {"power_loop", "beam_steering"}


def test_placement_contradicting_the_backbone_order_is_rejected() -> None:
    # The backbone already orders routing after sensing; "sensing after routing" closes a loop.
    contradictory = amc("sensing", after=("routing",))

    with pytest.raises(StageCycleError) as exc_info:
        compile_staged(control_binding("rogue", AMC_PLUGIN_ID), manifests=(contradictory,))

    error = assert_error(exc_info, "STAGE_DAG_CYCLE", 422)
    assert "sensing" in error.details["stages"]


def test_self_referential_placement_is_rejected() -> None:
    with pytest.raises(StageCycleError) as exc_info:
        compile_staged(
            control_binding("loop", AMC_PLUGIN_ID), manifests=(amc("loop", after=("loop",)),)
        )

    assert_error(exc_info, "STAGE_DAG_CYCLE", 422)


def test_reference_to_a_stage_nobody_declares_is_rejected() -> None:
    dangling = amc(after=("teleport",))

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_staged(control_binding("amc", AMC_PLUGIN_ID), manifests=(dangling,))

    # An unknown stage name is a broken declaration, not a cycle.
    assert type(exc_info.value) is SemanticValidationError
    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["unknown_stages"] == ["teleport"]


def test_control_policy_without_a_stage_placement_is_rejected() -> None:
    unplaced = control_manifest(AMC_PLUGIN_ID)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_staged(control_binding("amc", AMC_PLUGIN_ID), manifests=(unplaced,))

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "amc" in error.message
    assert AMC_PLUGIN_ID in error.message


def test_unused_backbone_stages_are_kept_as_empty_slots() -> None:
    plan = compile_staged()

    slots = {slot.stage_name: slot.instance_ids for slot in plan.control_dag}
    assert slots["resource_schedule"] == ()
    assert slots["routing"] == ()
