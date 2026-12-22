"""Official Scenario Preset bundles: they load with ``load_preset_file`` and compile (Seam S1).

The bundles name their plugins by ``(plugin_id, version)``; every id any bundle names resolves in
the platform's default registry — ``plugins_examples.official_manifests()`` — so each bundle here
compiles with exactly the manifests ``official_plugins()`` serves.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from plugins_examples import official_manifests
from wsim.compiler import (
    compile_scenario,
    interface_target_id,
    knob_owner_key,
    load_preset_file,
)
from wsim.contracts import (
    BuildPlan,
    CapabilityMismatchError,
    CollectedDataAsset,
    ConfidenceLevel,
    EngineCapabilityManifest,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    JammerSpec,
    LinkRole,
    ScenarioSpec,
)

from .support import (
    DEFAULT_OBSERVABLES,
    PASSTHROUGH,
    SYNTHETIC,
    TX_POWER_KNOB,
    engine_manifest,
    jammer_profile,
    link,
    model,
    terminal_profile,
    trace_asset,
    trace_binding,
)

PRESETS_DIR = Path(__file__).resolve().parents[2] / "presets_examples"
SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
BUNDLE_SUFFIXES = {".json", ".yaml", ".yml"}
OFFICIAL_BUNDLES = sorted(
    path.name for path in PRESETS_DIR.iterdir() if path.suffix in BUNDLE_SUFFIXES
)

# The registry the bundles compile against: the platform's own default. The official sensing
# manifest requires the observables it reads; the support engine manifest declares only the three
# the compiler tests exercise, so this one carries the full set the official plugins read.
OFFICIAL_PLUGINS = official_manifests()
OFFICIAL_ENGINE = EngineCapabilityManifest.model_validate(
    {
        **engine_manifest().model_dump(mode="json"),
        "observables": {
            **DEFAULT_OBSERVABLES,
            "noise_dbm": {"type": "number"},
            "center_freq_hz": {"type": "number", "exclusiveMinimum": 0},
            "tx_power_dbm": {"type": "number"},
        },
    }
)
SYNTHETIC_ENV = EnvironmentSpec(propagation=SYNTHETIC)
PASSTHROUGH_ENV = EnvironmentSpec(propagation=PASSTHROUGH)


def node(node_id: str, profile_id: str, *subnet_ids: str) -> HeterogeneousNodeSpec:
    return HeterogeneousNodeSpec(node_id=node_id, profile_id=profile_id, subnet_ids=subnet_ids)


def compile_with_bundle(
    name: str,
    scenario: ScenarioSpec,
    *,
    assets: dict[tuple[str, str], CollectedDataAsset] | None = None,
    engine: EngineCapabilityManifest | None = None,
) -> BuildPlan:
    """Reference the bundle from ``scenario`` and compile it through Seam S1."""
    preset = load_preset_file(PRESETS_DIR / name)
    reference = {"preset_refs": ({"preset_id": preset.preset_id, "version": preset.version},)}
    spec = ScenarioSpec.model_validate({**scenario.model_dump(mode="json"), **reference})
    return compile_scenario(
        spec,
        OFFICIAL_ENGINE if engine is None else engine,
        presets={(preset.preset_id, preset.version): preset},
        plugins=OFFICIAL_PLUGINS,
        assets=assets,
    )


def backbone() -> ScenarioSpec:
    """Two terminals, a relay and a gateway: what the TDMA backbone bundle's profiles are for."""
    return ScenarioSpec(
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


def red_blue() -> ScenarioSpec:
    """Two blue terminals under a red jammer: the red-blue bundle's own subject."""
    return ScenarioSpec(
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


def test_every_plugin_any_official_bundle_references_is_registered_by_official_plugins() -> None:
    """``official_plugins()`` is the registry the command line and the gateway serve by default:
    every id and version any official bundle names must resolve in it, or no scenario that
    references the bundle could even validate."""
    from wsim.scheduler import official_plugins

    referenced: set[tuple[str, str]] = set()
    for name in OFFICIAL_BUNDLES:
        preset = load_preset_file(PRESETS_DIR / name)
        referenced |= {
            (binding.plugin_id, binding.plugin_version)
            for binding in (*preset.plugin_bindings.values(), *preset.default_analyzers.values())
        }

    catalog = official_plugins()
    assert referenced
    assert referenced <= set(catalog.manifests)
    for key in referenced:
        assert catalog.manifests[key].version == key[1]


# --------------------------------------------------------------------------
# Each bundle compiles through Seam S1
# --------------------------------------------------------------------------


def test_tdma_backbone_bundle_compiles_a_relaying_backbone() -> None:
    plan = compile_with_bundle("tdma_backbone.yaml", backbone())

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


def _engine_without(observable: str) -> EngineCapabilityManifest:
    """The engine manifest the bundles compile against, publishing one observable fewer."""
    return OFFICIAL_ENGINE.model_copy(
        update={
            "observables": {
                key: schema
                for key, schema in OFFICIAL_ENGINE.observables.items()
                if key != observable
            }
        }
    )


def test_the_power_controller_compiles_for_an_engine_that_publishes_no_transmit_power() -> None:
    """The controller starts from its ``initial_tx_power_dbm`` parameter when no view reports a
    transmit power, so that observable is not one it requires of the engine."""
    plan = compile_with_bundle(
        "tdma_backbone.yaml", backbone(), engine=_engine_without("tx_power_dbm")
    )

    scheduled = {slot.stage_name: slot.instance_ids for slot in plan.control_dag}
    assert scheduled["spectrum_control"] == ("tx-power-control",)


def test_a_control_loop_is_refused_for_an_engine_that_publishes_no_channel() -> None:
    """Both the sensing stage and the jammer controller decide from the channel the views report:
    an engine that publishes none is refused before anything runs. (The controller alone skips any
    interface without a channel — its manifest names the observable for the same reason.)"""
    scenario = ScenarioSpec.model_validate(
        {
            **red_blue().model_dump(mode="json"),
            "node_profiles": {
                name: profile.model_dump(mode="json")
                for name, profile in (
                    ("terminal", terminal_profile()),
                    ("jammer", jammer_profile()),
                )
            },
            "nodes": {
                node_id: {**node.model_dump(mode="json"), "profile_id": "terminal"}
                for node_id, node in red_blue().nodes.items()
                if node_id != "red"
            }
            | {"red": {**red_blue().nodes["red"].model_dump(mode="json"), "profile_id": "jammer"}},
            "plugin_bindings": {
                # The controller reads what the sensing stage publishes, so sensing is bound too.
                "spectrum-sensing": {
                    "instance_id": "spectrum-sensing",
                    "plugin_id": "spectrum.sensing",
                    "plugin_version": "1.0.0",
                    "scope": {"all_nodes": True},
                    "trigger": {"kind": "periodic", "interval_ms": 100.0},
                    "params": {},
                },
                "red-reactive-jam": {
                    "instance_id": "red-reactive-jam",
                    "plugin_id": "jam.reactive",
                    "plugin_version": "1.0.0",
                    "scope": {"roles": ["jammer"]},
                    "trigger": {
                        "kind": "windowed_event",
                        "event_kind": "jamming_decision",
                        "min_cooldown_ms": 250.0,
                    },
                    "params": {},
                },
            },
        }
    )

    with pytest.raises(CapabilityMismatchError) as refused:
        compile_scenario(scenario, _engine_without("center_freq_hz"), plugins=OFFICIAL_PLUGINS)

    assert refused.value.details["missing_observables"] == ["center_freq_hz"]


def test_red_blue_jamming_bundle_gives_blue_and_red_disjoint_control() -> None:
    plan = compile_with_bundle("red_blue_jamming.json", red_blue())

    owners = plan.scoped_knob_owners
    power = {
        node_id: knob_owner_key(interface_target_id(node_id, "rf0"), TX_POWER_KNOB)
        for node_id in ("b0", "b1", "red")
    }
    assert {owners[power["b0"]], owners[power["b1"]]} == {"blue-power-control"}
    assert owners[power["red"]] == "red-reactive-jam"
    assert len(owners) == 3
    assert set(plan.scoped_blackboard_owners.values()) == {"spectrum-sensing"}
