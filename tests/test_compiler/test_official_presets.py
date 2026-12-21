"""Official Scenario Preset bundles: they load with ``load_preset_file`` and compile (Seam S1)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from wsim.compiler import (
    compile_scenario,
    interface_target_id,
    knob_owner_key,
    load_preset_file,
)
from wsim.contracts import (
    BuildPlan,
    CollectedDataAsset,
    ConfidenceLevel,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    JammerSpec,
    LinkRole,
    ScenarioSpec,
)

from .support import (
    OCCUPANCY_TOPIC,
    PASSTHROUGH,
    SYNTHETIC,
    TX_POWER_KNOB,
    analyzer_manifest,
    control_manifest,
    engine_manifest,
    link,
    model,
    power_control_manifest,
    sensing_manifest,
    trace_asset,
    trace_binding,
)

PRESETS_DIR = Path(__file__).resolve().parents[2] / "presets_examples"
SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
BUNDLE_SUFFIXES = {".json", ".yaml", ".yml"}
OFFICIAL_BUNDLES = sorted(
    path.name for path in PRESETS_DIR.iterdir() if path.suffix in BUNDLE_SUFFIXES
)

# The plugin manifests the official bundles reference. Bundles name plugins by (id, version);
# the registry itself is supplied by the platform, so the tests provide matching manifests.
OFFICIAL_PLUGINS = {
    ("analyzer.delivery_stats", "1.0.0"): analyzer_manifest(),
    ("spectrum.power_control", "1.0.0"): power_control_manifest(),
    ("spectrum.sensing", "1.0.0"): sensing_manifest(),
    ("jam.reactive", "1.0.0"): control_manifest(
        "jam.reactive",
        stage="spectrum_control",
        writes_knobs=(TX_POWER_KNOB,),
        reads_blackboard_topics=(OCCUPANCY_TOPIC,),
    ),
}
SYNTHETIC_ENV = EnvironmentSpec(propagation=SYNTHETIC)
PASSTHROUGH_ENV = EnvironmentSpec(propagation=PASSTHROUGH)


def node(node_id: str, profile_id: str, *subnet_ids: str) -> HeterogeneousNodeSpec:
    return HeterogeneousNodeSpec(node_id=node_id, profile_id=profile_id, subnet_ids=subnet_ids)


def compile_with_bundle(
    name: str,
    scenario: ScenarioSpec,
    *,
    assets: dict[tuple[str, str], CollectedDataAsset] | None = None,
) -> BuildPlan:
    """Reference the bundle from ``scenario`` and compile it through Seam S1."""
    preset = load_preset_file(PRESETS_DIR / name)
    reference = {"preset_refs": ({"preset_id": preset.preset_id, "version": preset.version},)}
    spec = ScenarioSpec.model_validate({**scenario.model_dump(mode="json"), **reference})
    return compile_scenario(
        spec,
        engine_manifest(),
        presets={(preset.preset_id, preset.version): preset},
        plugins=OFFICIAL_PLUGINS,
        assets=assets,
    )


# --------------------------------------------------------------------------
# Shape of the shipped examples
# --------------------------------------------------------------------------


def test_at_least_two_official_bundles_ship_in_both_yaml_and_json() -> None:
    assert len(OFFICIAL_BUNDLES) >= 2
    assert any(name.endswith(".yaml") for name in OFFICIAL_BUNDLES)
    assert any(name.endswith(".json") for name in OFFICIAL_BUNDLES)


@pytest.mark.parametrize("name", OFFICIAL_BUNDLES)
def test_official_bundle_loads_and_conforms_to_the_frozen_json_schema(name: str) -> None:
    preset = load_preset_file(PRESETS_DIR / name)
    schema = json.loads((SCHEMAS_DIR / "scenario_preset.schema.json").read_text(encoding="utf-8"))

    jsonschema.validate(preset.model_dump(mode="json"), schema)

    assert preset.preset_id.startswith("wsim.")
    assert preset.version.count(".") == 2


@pytest.mark.parametrize("name", OFFICIAL_BUNDLES)
def test_every_plugin_an_official_bundle_references_is_declared_by_id_and_version(
    name: str,
) -> None:
    preset = load_preset_file(PRESETS_DIR / name)
    referenced = {
        (binding.plugin_id, binding.plugin_version)
        for binding in (*preset.plugin_bindings.values(), *preset.default_analyzers.values())
    }

    assert referenced, "an official bundle should demonstrate at least one plugin binding"
    assert referenced <= set(OFFICIAL_PLUGINS)


# --------------------------------------------------------------------------
# Each bundle compiles through Seam S1
# --------------------------------------------------------------------------


def test_tdma_backbone_bundle_compiles_a_relaying_backbone() -> None:
    scenario = ScenarioSpec(
        scenario_id="backbone-example",
        duration_s=10.0,
        environment=SYNTHETIC_ENV,
        nodes={
            "t0": node("t0", "terminal"),
            "t1": node("t1", "terminal"),
            "r0": node("r0", "relay", "alpha", "core"),
            "g0": node("g0", "gateway", "core"),
        },
        logical_links={
            "t0-r0": link("t0-r0", "t0", "rf0", "r0", "rf0", LinkRole.ACCESS),
            "t1-r0": link("t1-r0", "t1", "rf0", "r0", "rf0", LinkRole.ACCESS),
            "r0-g0": link("r0-g0", "r0", "rf1", "g0", "rf0", LinkRole.RELAY),
        },
    )

    plan = compile_with_bundle("tdma_backbone.yaml", scenario)

    scheduled = {slot.stage_name: slot.instance_ids for slot in plan.control_dag}
    assert scheduled["sensing"] == ("spectrum-sensing",)
    assert scheduled["spectrum_control"] == ("tx-power-control",)
    # The controller is scoped to terminals: relay and gateway radios stay untouched.
    assert set(plan.scoped_knob_owners) == {
        knob_owner_key(interface_target_id(terminal, "rf0"), TX_POWER_KNOB)
        for terminal in ("t0", "t1")
    }
    # The bundle's default analyzer is inherited and locked, but never scheduled.
    assert "delivery-report" in plan.expanded_scenario.plugin_bindings
    assert "delivery-report" not in {i for slot in plan.control_dag for i in slot.instance_ids}
    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_measured_link_replay_bundle_compiles_to_measured_replay() -> None:
    asset = trace_asset()
    scenario = ScenarioSpec(
        scenario_id="measured-example",
        duration_s=10.0,
        # A preset carries no environment: measured loss requires passthrough propagation, and
        # the Collected Data Asset bindings belong to the scenario that references the preset.
        environment=PASSTHROUGH_ENV,
        nodes={"a": node("a", "measured-terminal"), "b": node("b", "measured-terminal")},
        logical_links={"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)},
        data_bindings=(trace_binding(asset, node_ids=("a", "b"), interface_ids=("rf0",)),),
    )

    plan = compile_with_bundle(
        "measured_link_replay.yaml", scenario, assets={("field-link-01", "1.0.0"): asset}
    )

    assert plan.confidence_level is ConfidenceLevel.MEASURED_REPLAY
    assert (
        plan.expanded_scenario.node_profiles["measured-terminal"].interfaces[0].channel_mode.value
        == "measured_loss_trace"
    )


def test_red_blue_jamming_bundle_gives_blue_and_red_disjoint_control() -> None:
    scenario = ScenarioSpec(
        scenario_id="red-blue-example",
        duration_s=10.0,
        environment=SYNTHETIC_ENV,
        nodes={
            "b0": node("b0", "blue-terminal"),
            "b1": node("b1", "blue-terminal"),
            "red": node("red", "red-jammer", "red"),
        },
        logical_links={"b0-b1": link("b0-b1", "b0", "rf0", "b1", "rf0", LinkRole.ACCESS)},
        jammers={
            "red-wideband": JammerSpec(
                jammer_id="red-wideband",
                node_id="red",
                interface_id="rf0",
                waveform=model("jam.wideband.v1", duty_cycle=1.0),
            )
        },
    )

    plan = compile_with_bundle("red_blue_jamming.json", scenario)

    owners = plan.scoped_knob_owners
    power = {
        node_id: knob_owner_key(interface_target_id(node_id, "rf0"), TX_POWER_KNOB)
        for node_id in ("b0", "b1", "red")
    }
    assert {owners[power["b0"]], owners[power["b1"]]} == {"blue-power-control"}
    assert owners[power["red"]] == "red-reactive-jam"
    assert len(owners) == 3
    assert set(plan.scoped_blackboard_owners.values()) == {"spectrum-sensing"}
