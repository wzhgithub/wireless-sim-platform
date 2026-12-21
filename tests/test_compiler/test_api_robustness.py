"""API robustness of Seam S1: input isolation, registry identity, and the scope-expansion seam."""

from __future__ import annotations

import pytest

from wsim.compiler import (
    GLOBAL_TARGET_ID,
    compile_scenario,
    expand_control_scope,
    interface_target_id,
    node_target_id,
    subnet_target_id,
    target_level_of,
)
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityMode,
    ControlScope,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    KnobTargetLevel,
    NodeProfile,
    NodeRole,
    PresetMergeError,
    PresetRef,
    PrimitiveCategory,
    PrimitiveSchema,
    ResourceNotFoundError,
    ScenarioPreset,
    ScenarioSpec,
    sha256_canonical,
)

from .support import (
    BACKBONE_PRESET_ID,
    BACKBONE_PRESET_VERSION,
    INTERFACE_COUNT,
    PASSTHROUGH,
    POWER_PLUGIN_ID,
    TX_POWER_KNOB,
    assert_error,
    backbone_preset,
    control_binding,
    control_manifest,
    engine_manifest,
    happy_plugins,
    happy_scenario,
    interface,
    link_replay_scenario,
    model,
    physical_scenario,
    terminal_profile,
    trace_asset,
    with_bindings,
)

# --------------------------------------------------------------------------
# A BuildPlan never aliases caller-owned mutable state
# --------------------------------------------------------------------------


def compile_this(spec: ScenarioSpec) -> BuildPlan:
    """Compile exactly the scenario object the test holds (no fresh copy)."""
    presets = {(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()}
    return compile_scenario(spec, engine_manifest(), presets=presets, plugins=happy_plugins())


def test_editing_the_input_scenario_after_compilation_does_not_change_the_plan() -> None:
    spec = happy_scenario()
    binding = spec.plugin_bindings["power_control"]

    plan = compile_this(spec)

    # FrozenModel is shallow-frozen: the params dict inside a binding is still mutable.
    binding.params["late_edit"] = True
    spec.environment.propagation.params["exponent"] = 9.0

    assert plan.expanded_scenario.plugin_bindings["power_control"].params == {}
    assert plan.expanded_scenario.environment.propagation.params == {"exponent": 3.0}
    assert plan.scenario_canonical_digest == sha256_canonical(plan.expanded_scenario)


def test_editing_the_plan_does_not_change_the_callers_scenario() -> None:
    spec = happy_scenario()

    plan = compile_this(spec)

    plan.expanded_scenario.environment.propagation.params["exponent"] = 9.0
    plan.expanded_scenario.node_profiles["terminal"].interfaces[0].antenna.params["gain"] = 1

    assert spec.environment.propagation.params == {"exponent": 3.0}
    assert spec.node_profiles["terminal"].interfaces[0].antenna.params == {}


def test_compiling_the_same_scenario_twice_yields_independent_equal_plans() -> None:
    first = compile_this(happy_scenario())
    second = compile_this(happy_scenario())

    assert first == second
    assert first.expanded_scenario is not second.expanded_scenario


# --------------------------------------------------------------------------
# A registry must return the resource that was asked for
# --------------------------------------------------------------------------


def test_plugin_registry_returning_a_manifest_for_another_version_is_rejected() -> None:
    spec = with_bindings(physical_scenario(), control_binding("power_control", POWER_PLUGIN_ID))
    standalone = control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=(TX_POWER_KNOB,)
    )
    misfiled = standalone.model_copy(update={"version": "0.9.0"})

    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_scenario(spec, engine_manifest(), plugins={(POWER_PLUGIN_ID, "1.0.0"): misfiled})

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details["plugin_id"] == POWER_PLUGIN_ID
    assert error.details["version"] == "1.0.0"


def test_asset_registry_returning_a_record_for_another_version_is_rejected() -> None:
    spec, _ = link_replay_scenario(
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE, propagation=PASSTHROUGH
    )
    misfiled = trace_asset(version="0.9.0")

    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_scenario(spec, engine_manifest(), assets={("field-link-01", "1.0.0"): misfiled})

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details == {"asset_id": "field-link-01", "version": "1.0.0"}


def test_preset_registry_returning_a_bundle_for_another_version_is_rejected() -> None:
    misfiled = backbone_preset().model_copy(update={"version": "9.9.9"})

    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_scenario(
            physical_scenario(inherit_preset=True),
            engine_manifest(),
            presets={(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): misfiled},
        )

    assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)


def test_preset_level_remove_ids_may_not_name_an_unknown_section() -> None:
    broken = ScenarioPreset(
        preset_id=BACKBONE_PRESET_ID,
        version=BACKBONE_PRESET_VERSION,
        remove_ids={"traffic_flows": ("flow-00",)},
    )
    spec = ScenarioSpec(
        scenario_id="bad-preset",
        duration_s=5.0,
        preset_refs=(PresetRef(preset_id=broken.preset_id, version=broken.version),),
        environment=physical_scenario().environment,
        nodes={
            "a": HeterogeneousNodeSpec(
                node_id="a",
                profile_id="terminal",
                position_m=(0.0, 0.0, 1.5),
                metadata={"origin": "robustness-test"},
            )
        },
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_scenario(
            spec, engine_manifest(), presets={(broken.preset_id, broken.version): broken}
        )

    error = assert_error(exc_info, "PRESET_MERGE_ERROR", 422)
    assert "traffic_flows" in error.message


def test_jammer_may_mount_a_mac_that_declares_it_has_no_receiver() -> None:
    no_receiver = PrimitiveSchema(
        primitive_id="mac.no_rx.v1",
        category=PrimitiveCategory.MAC,
        version="1.0.0",
        params_json_schema={"type": "object"},
    )
    spec = ScenarioSpec(
        scenario_id="tx-only-jammer",
        duration_s=5.0,
        environment=physical_scenario().environment,
        node_profiles={
            "jammer": NodeProfile(
                profile_id="jammer",
                role=NodeRole.JAMMER,
                mobility=model("mob.static.v1"),
                interfaces=(interface("rf0", stack="mac.no_rx.v1"),),
            )
        },
        nodes={"red": HeterogeneousNodeSpec(node_id="red", profile_id="jammer")},
    )

    plan = compile_scenario(spec, engine_manifest(extra_primitives=(no_receiver,)))

    assert plan.creation_order == ("node_profile:jammer", "node:red", "interface:red:rf0")


# --------------------------------------------------------------------------
# Public seam: expand_control_scope
# --------------------------------------------------------------------------


def targets(scope: ControlScope) -> set[str]:
    return set(expand_control_scope(scope, physical_scenario()))


def test_node_scope_covers_the_node_and_its_radio_interfaces() -> None:
    assert targets(ControlScope(node_ids=("r0",))) == {
        node_target_id("r0"),
        interface_target_id("r0", "rf0"),
        interface_target_id("r0", "rf1"),
    }


def test_interface_scope_covers_exactly_that_interface() -> None:
    scope = ControlScope(interface_refs=(InterfaceTargetRef(node_id="r0", interface_id="rf1"),))

    assert targets(scope) == {interface_target_id("r0", "rf1")}


def test_subnet_scope_covers_the_subnet_its_members_and_their_interfaces() -> None:
    members = {n for n, node in physical_scenario().nodes.items() if "core" in node.subnet_ids}
    expanded = targets(ControlScope(subnet_ids=("core",)))

    assert subnet_target_id("core") in expanded
    assert {node_target_id(member) for member in members} <= expanded
    # Terminals belong to alpha/bravo only, so none of their targets leaks into a core scope.
    assert not expanded & {node_target_id("t00"), interface_target_id("t00", "rf0")}
    assert subnet_target_id("alpha") not in expanded


def test_role_scope_covers_every_node_with_that_role() -> None:
    assert targets(ControlScope(roles=(NodeRole.JAMMER,))) == {
        node_target_id("j0"),
        interface_target_id("j0", "rf0"),
        node_target_id("j1"),
        interface_target_id("j1", "rf0"),
    }


def test_all_nodes_scope_covers_global_every_subnet_node_and_interface() -> None:
    spec = physical_scenario()
    every_target = (
        {GLOBAL_TARGET_ID}
        | {subnet_target_id(s) for s in ("alpha", "bravo", "core", "red")}
        | {node_target_id(n) for n in spec.nodes}
        | {
            interface_target_id(n, i.interface_id)
            for n, node in spec.nodes.items()
            for i in spec.node_profiles[node.profile_id].interfaces
        }
    )

    expanded = targets(ControlScope(all_nodes=True))

    assert expanded == every_target
    assert len(expanded) == 1 + 4 + 64 + INTERFACE_COUNT


def test_expand_control_scope_is_sorted_and_independent_of_selector_order() -> None:
    forward = ControlScope(node_ids=("t01", "t00"), subnet_ids=("alpha", "bravo"))
    backward = ControlScope(subnet_ids=("bravo", "alpha"), node_ids=("t00", "t01"))

    expanded = expand_control_scope(forward, physical_scenario())

    assert list(expanded) == sorted(expanded)
    assert expanded == expand_control_scope(backward, physical_scenario())


def test_union_of_selectors_is_the_union_of_their_closures() -> None:
    node_only = targets(ControlScope(node_ids=("g0",)))
    subnet_only = targets(ControlScope(subnet_ids=("red",)))

    both = targets(ControlScope(node_ids=("g0",), subnet_ids=("red",)))

    assert both == node_only | subnet_only


def test_empty_scope_expands_to_no_target() -> None:
    assert expand_control_scope(ControlScope(), physical_scenario()) == ()


@pytest.mark.parametrize(
    ("target_id", "level"),
    [
        ("node:n0", KnobTargetLevel.NODE),
        ("iface:n0:rf0", KnobTargetLevel.INTERFACE),
        ("subnet:s0", KnobTargetLevel.SUBNET),
        ("global", KnobTargetLevel.GLOBAL),
    ],
)
def test_target_level_of_reads_back_the_canonical_target_format(
    target_id: str, level: KnobTargetLevel
) -> None:
    assert target_level_of(target_id) is level


@pytest.mark.parametrize("malformed", ["iface:malformed", "node:", "subnet:", "n0:rf0", ""])
def test_target_level_of_rejects_malformed_target_ids(malformed: str) -> None:
    assert target_level_of(malformed) is None


# --------------------------------------------------------------------------
# Canonical form of the expanded scenario
# --------------------------------------------------------------------------


def test_expanded_scenario_sorts_set_like_selectors_and_keeps_positions() -> None:
    spec = physical_scenario().model_copy(
        update={
            "nodes": {
                "solo": HeterogeneousNodeSpec(
                    node_id="solo",
                    profile_id="terminal",
                    subnet_ids=("bravo", "alpha", "bravo"),
                    position_m=(30.0, 10.0, 2.0),
                )
            },
            "logical_links": {},
            "traffic_flows": {},
            "jammers": {},
            "faults": {},
        }
    )
    duplicate_binding = spec.data_bindings + spec.data_bindings

    plan = compile_scenario(
        spec.model_copy(update={"data_bindings": (*spec.data_bindings, *duplicate_binding)}),
        engine_manifest(),
    )

    node = plan.expanded_scenario.nodes["solo"]
    assert node.subnet_ids == ("alpha", "bravo")  # sorted, de-duplicated
    assert node.position_m == (30.0, 10.0, 2.0)  # x/y/z order is meaning-bearing


def test_preset_application_order_decides_which_same_id_definition_wins() -> None:
    loud = terminal_profile(tx_power_dbm=30.0)
    quiet = terminal_profile(tx_power_dbm=10.0)
    presets = {
        ("wsim.loud", "1.0.0"): ScenarioPreset(
            preset_id="wsim.loud", version="1.0.0", node_profiles={"terminal": loud}
        ),
        ("wsim.quiet", "1.0.0"): ScenarioPreset(
            preset_id="wsim.quiet", version="1.0.0", node_profiles={"terminal": quiet}
        ),
    }

    def compile_in(*preset_ids: str) -> BuildPlan:
        refs = tuple(PresetRef(preset_id=p, version="1.0.0") for p in preset_ids)
        spec = ScenarioSpec(
            scenario_id="ordering",
            duration_s=5.0,
            preset_refs=refs,
            environment=physical_scenario().environment,
            nodes={"a": HeterogeneousNodeSpec(node_id="a", profile_id="terminal")},
        )
        return compile_scenario(spec, engine_manifest(), presets=presets)

    loud_first = compile_in("wsim.loud", "wsim.quiet")
    quiet_first = compile_in("wsim.quiet", "wsim.loud")

    assert loud_first.expanded_scenario.node_profiles["terminal"].interfaces[0].tx_power_dbm == 10.0
    assert (
        quiet_first.expanded_scenario.node_profiles["terminal"].interfaces[0].tx_power_dbm == 30.0
    )
    assert loud_first.scenario_canonical_digest != quiet_first.scenario_canonical_digest
