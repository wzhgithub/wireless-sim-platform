"""Scoped single-writer arbitration and Control Blackboard dependencies (Seam S1)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from wsim.compiler import (
    GLOBAL_TARGET_ID,
    blackboard_owner_key,
    compile_scenario,
    interface_target_id,
    knob_owner_key,
    subnet_target_id,
)
from wsim.contracts import (
    BuildPlan,
    ControlScope,
    InterfaceTargetRef,
    NodeRole,
    PluginBinding,
    PluginManifest,
    ScenarioSpec,
    SemanticValidationError,
    SingleWriterConflictError,
)

from .support import (
    CENTER_FREQ_KNOB,
    GLOBAL_INR_KNOB,
    INTERFACE_COUNT,
    NODE_SLEEP_KNOB,
    SUBNET_FRAME_KNOB,
    TX_POWER_KNOB,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    physical_scenario,
    with_bindings,
)

TOPIC = "spectrum_occupancy"
EVERYWHERE = ControlScope(all_nodes=True)
ALPHA = ControlScope(subnet_ids=("alpha",))
BRAVO = ControlScope(subnet_ids=("bravo",))
T00 = ControlScope(node_ids=("t00",))
T00_RF0 = ControlScope(interface_refs=(InterfaceTargetRef(node_id="t00", interface_id="rf0"),))


def plugin(
    plugin_id: str,
    *,
    stage: str = "spectrum_control",
    writes_knobs: Sequence[str] = (TX_POWER_KNOB,),
    writes_topics: Sequence[str] = (),
    reads_topics: Sequence[str] = (),
) -> PluginManifest:
    return control_manifest(
        plugin_id,
        stage=stage,
        writes_knobs=writes_knobs,
        writes_blackboard_topics=writes_topics,
        reads_blackboard_topics=reads_topics,
    )


def bound(instance_id: str, scope: ControlScope, plugin_id: str) -> PluginBinding:
    return control_binding(instance_id, plugin_id, scope=scope)


def compile_arbitrated(*bindings: PluginBinding, manifests: Sequence[PluginManifest]) -> BuildPlan:
    plugins = {(manifest.plugin_id, manifest.version): manifest for manifest in manifests}
    assert len(plugins) == len(manifests), "each test plugin needs its own plugin id"
    return compile_scenario(
        with_bindings(physical_scenario(), *bindings), engine_manifest(), plugins=plugins
    )


def interfaces_in(spec: ScenarioSpec, subnet: str) -> set[str]:
    return {
        interface_target_id(node_id, interface.interface_id)
        for node_id, node in spec.nodes.items()
        if subnet in node.subnet_ids
        for interface in spec.node_profiles[node.profile_id].interfaces
    }


def knob_keys(targets: set[str], knob_id: str) -> set[str]:
    return {knob_owner_key(target, knob_id) for target in targets}


def owners_of(plan: BuildPlan) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for key, owner in plan.scoped_knob_owners.items():
        owners.setdefault(owner, set()).add(key)
    return owners


# --------------------------------------------------------------------------
# Disjoint scopes coexist
# --------------------------------------------------------------------------


def test_disjoint_subnet_scopes_writing_the_same_knob_coexist() -> None:
    plan = compile_arbitrated(
        bound("alpha_power", ALPHA, "power.subnet"),
        bound("bravo_power", BRAVO, "power.subnet"),
        manifests=(plugin("power.subnet"),),
    )

    spec = plan.expanded_scenario
    owners = owners_of(plan)
    alpha = knob_keys(interfaces_in(spec, "alpha"), TX_POWER_KNOB)
    bravo = knob_keys(interfaces_in(spec, "bravo"), TX_POWER_KNOB)
    assert alpha and bravo and not alpha & bravo
    assert owners == {"alpha_power": alpha, "bravo_power": bravo}
    # Gateways belong to the core subnet only: nobody may own their transmit power.
    core_only = (
        interfaces_in(spec, "core") - interfaces_in(spec, "alpha") - interfaces_in(spec, "bravo")
    )
    assert core_only and not knob_keys(core_only, TX_POWER_KNOB) & set(plan.scoped_knob_owners)


def test_blue_terminal_and_red_jammer_controllers_coexist() -> None:
    blue = ControlScope(roles=(NodeRole.TERMINAL,))
    red = ControlScope(roles=(NodeRole.JAMMER,))

    plan = compile_arbitrated(
        bound("blue_power", blue, "power.blue"),
        bound("red_power", red, "power.red"),
        manifests=(plugin("power.blue"), plugin("power.red")),
    )

    owners = owners_of(plan)
    assert owners["red_power"] == knob_keys(
        {interface_target_id("j0", "rf0"), interface_target_id("j1", "rf0")}, TX_POWER_KNOB
    )
    assert knob_owner_key(interface_target_id("t00", "rf0"), TX_POWER_KNOB) in owners["blue_power"]


def test_64_per_node_agents_coexist_with_distinct_owners() -> None:
    spec = physical_scenario()
    node_ids = sorted(spec.nodes)
    agents = tuple(
        bound(f"agent-{node_id}", ControlScope(node_ids=(node_id,)), "power.agent")
        for node_id in node_ids
    )

    plan = compile_arbitrated(*agents, manifests=(plugin("power.agent"),))

    owners = owners_of(plan)
    assert len(agents) == 64
    assert len(plan.scoped_knob_owners) == INTERFACE_COUNT
    for node_id in node_ids:
        interfaces = {
            interface_target_id(node_id, interface.interface_id)
            for interface in spec.node_profiles[spec.nodes[node_id].profile_id].interfaces
        }
        assert owners[f"agent-{node_id}"] == knob_keys(interfaces, TX_POWER_KNOB)


def test_overlapping_scopes_writing_different_knobs_do_not_conflict() -> None:
    plan = compile_arbitrated(
        bound("power", EVERYWHERE, "power.tx"),
        bound("frequency", EVERYWHERE, "power.freq"),
        manifests=(plugin("power.tx"), plugin("power.freq", writes_knobs=(CENTER_FREQ_KNOB,))),
    )

    owners = owners_of(plan)
    assert set(owners) == {"power", "frequency"}
    assert {key.rsplit("::", 1)[1] for key in owners["power"]} == {TX_POWER_KNOB}
    assert {key.rsplit("::", 1)[1] for key in owners["frequency"]} == {CENTER_FREQ_KNOB}


# --------------------------------------------------------------------------
# Overlapping writers of one knob or topic are rejected
# --------------------------------------------------------------------------


def test_all_nodes_scope_overlapping_a_specific_node_is_rejected() -> None:
    with pytest.raises(SingleWriterConflictError) as exc_info:
        compile_arbitrated(
            bound("global_power", EVERYWHERE, "power.tx"),
            bound("node_power", T00, "power.tx"),
            manifests=(plugin("power.tx"),),
        )

    error = assert_error(exc_info, "SINGLE_WRITER_CONFLICT", 422)
    assert error.details["knob_id"] == TX_POWER_KNOB
    assert error.details["target_id"] == interface_target_id("t00", "rf0")
    assert {error.details["owner"], error.details["claimant"]} == {"global_power", "node_power"}


def test_subnet_scope_overlapping_one_member_interface_is_rejected() -> None:
    with pytest.raises(SingleWriterConflictError) as exc_info:
        compile_arbitrated(
            bound("alpha_power", ALPHA, "power.tx"),
            bound("t00_power", T00_RF0, "power.tx"),
            manifests=(plugin("power.tx"),),
        )

    error = assert_error(exc_info, "SINGLE_WRITER_CONFLICT", 422)
    assert error.details["target_id"] == interface_target_id("t00", "rf0")


def test_role_scope_overlapping_an_explicit_node_scope_is_rejected() -> None:
    terminals = ControlScope(roles=(NodeRole.TERMINAL,))

    with pytest.raises(SingleWriterConflictError):
        compile_arbitrated(
            bound("terminals_power", terminals, "power.tx"),
            bound("t00_power", T00, "power.tx"),
            manifests=(plugin("power.tx"),),
        )


def test_instances_of_different_plugins_contending_for_one_knob_are_rejected() -> None:
    with pytest.raises(SingleWriterConflictError) as exc_info:
        compile_arbitrated(
            bound("a", T00, "power.first"),
            bound("b", T00, "power.second"),
            manifests=(plugin("power.first"), plugin("power.second")),
        )

    error = assert_error(exc_info, "SINGLE_WRITER_CONFLICT", 422)
    assert {error.details["owner"], error.details["claimant"]} == {"a", "b"}


def test_overlapping_blackboard_topic_writers_are_rejected() -> None:
    sensing = plugin("sensing.shared", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,))

    with pytest.raises(SingleWriterConflictError) as exc_info:
        compile_arbitrated(
            bound("wide_sensing", EVERYWHERE, "sensing.shared"),
            bound("narrow_sensing", T00, "sensing.shared"),
            manifests=(sensing,),
        )

    error = assert_error(exc_info, "SINGLE_WRITER_CONFLICT", 422)
    assert error.details["topic"] == TOPIC
    assert error.details["target_id"] == interface_target_id("t00", "rf0")


def test_blackboard_topic_writers_on_disjoint_scopes_coexist() -> None:
    sensing = plugin("sensing.subnet", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,))

    plan = compile_arbitrated(
        bound("alpha_sensing", ALPHA, "sensing.subnet"),
        bound("bravo_sensing", BRAVO, "sensing.subnet"),
        manifests=(sensing,),
    )

    topic_owners = {
        key.rsplit("::", 1)[0]: owner
        for key, owner in plan.scoped_blackboard_owners.items()
        if key.endswith(f"::{TOPIC}")
    }
    assert topic_owners[subnet_target_id("alpha")] == "alpha_sensing"
    assert topic_owners[subnet_target_id("bravo")] == "bravo_sensing"
    assert topic_owners[interface_target_id("t00", "rf0")] == "alpha_sensing"
    assert subnet_target_id("core") not in topic_owners
    assert plan.scoped_knob_owners == {}


def test_the_same_topic_and_knob_may_be_written_by_different_instances() -> None:
    plan = compile_arbitrated(
        bound("sensing", EVERYWHERE, "sensing.shared"),
        bound("power", EVERYWHERE, "power.tx"),
        manifests=(
            plugin("sensing.shared", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,)),
            plugin("power.tx"),
        ),
    )

    assert set(plan.scoped_blackboard_owners) == {
        blackboard_owner_key(target, TOPIC) for target in _closure(plan, "sensing")
    }
    assert set(plan.scoped_blackboard_owners.values()) == {"sensing"}
    assert set(plan.scoped_knob_owners.values()) == {"power"}


def _closure(plan: BuildPlan, instance_id: str) -> set[str]:
    """Every canonical target an ``all_nodes`` scope covers in the compiled scenario."""
    spec = plan.expanded_scenario
    targets = {GLOBAL_TARGET_ID}
    targets.update(
        subnet_target_id(subnet)
        for subnet in {s for n in spec.nodes.values() for s in n.subnet_ids}
    )
    targets.update(f"node:{node_id}" for node_id in spec.nodes)
    targets.update(
        interface_target_id(node_id, interface.interface_id)
        for node_id, node in spec.nodes.items()
        for interface in spec.node_profiles[node.profile_id].interfaces
    )
    return targets


# --------------------------------------------------------------------------
# Every blackboard read needs an upstream writer
# --------------------------------------------------------------------------


def test_reading_a_topic_nobody_writes_is_rejected() -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("blind_consumer", EVERYWHERE, "consumer.blind"),
            manifests=(plugin("consumer.blind", reads_topics=(TOPIC,)),),
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["topic"] == TOPIC
    assert error.details["instance_id"] == "blind_consumer"


@pytest.mark.parametrize(
    ("writer_stage", "reader_stage"),
    [
        ("spectrum_control", "spectrum_control"),
        ("resource_schedule", "spectrum_control"),
        ("routing", "sensing"),
    ],
    ids=["same-stage", "later-stage", "much-later-stage"],
)
def test_reading_a_topic_written_in_the_same_or_a_later_stage_is_rejected(
    writer_stage: str, reader_stage: str
) -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("producer", EVERYWHERE, "sensing.late"),
            bound("consumer", EVERYWHERE, "consumer.early"),
            manifests=(
                plugin("sensing.late", stage=writer_stage, writes_knobs=(), writes_topics=(TOPIC,)),
                plugin(
                    "consumer.early", stage=reader_stage, writes_knobs=(), reads_topics=(TOPIC,)
                ),
            ),
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["instance_id"] == "consumer"
    assert error.details["non_upstream_writers"] == ["producer"]


def test_reading_a_topic_whose_writers_cover_none_of_the_readers_scope_is_rejected() -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("bravo_sensing", BRAVO, "sensing.bravo"),
            bound("alpha_consumer", ALPHA, "consumer.alpha"),
            manifests=(
                plugin("sensing.bravo", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,)),
                plugin("consumer.alpha", reads_topics=(TOPIC,)),
            ),
        )

    assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)


def test_cross_stage_handoff_compiles_for_overlapping_scopes() -> None:
    plan = compile_arbitrated(
        bound("sensing", EVERYWHERE, "sensing.shared"),
        bound("alpha_consumer", ALPHA, "consumer.subnet"),
        bound("t00_consumer", T00, "consumer.node"),
        manifests=(
            plugin("sensing.shared", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,)),
            plugin("consumer.subnet", writes_knobs=(), reads_topics=(TOPIC,)),
            plugin("consumer.node", writes_knobs=(), reads_topics=(TOPIC,)),
        ),
    )

    scheduled = {slot.stage_name: slot.instance_ids for slot in plan.control_dag}
    assert scheduled["sensing"] == ("sensing",)
    assert scheduled["spectrum_control"] == ("alpha_consumer", "t00_consumer")


def test_an_instance_may_read_one_topic_and_write_another() -> None:
    plan = compile_arbitrated(
        bound("sensing", EVERYWHERE, "sensing.shared"),
        bound("accumulator", T00, "accumulator"),
        manifests=(
            plugin("sensing.shared", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,)),
            plugin(
                "accumulator",
                writes_knobs=(),
                writes_topics=("accumulated_occupancy",),
                reads_topics=(TOPIC,),
            ),
        ),
    )

    owners = plan.scoped_blackboard_owners
    assert owners[blackboard_owner_key(interface_target_id("t00", "rf0"), TOPIC)] == "sensing"
    assert (
        owners[blackboard_owner_key(interface_target_id("t00", "rf0"), "accumulated_occupancy")]
        == "accumulator"
    )


def test_writing_a_topic_an_upstream_instance_already_writes_is_rejected() -> None:
    # Read-modify-write of a topic collides with its own upstream writer on a shared target.
    with pytest.raises(SingleWriterConflictError):
        compile_arbitrated(
            bound("sensing", EVERYWHERE, "sensing.shared"),
            bound("accumulator", T00, "accumulator"),
            manifests=(
                plugin("sensing.shared", stage="sensing", writes_knobs=(), writes_topics=(TOPIC,)),
                plugin(
                    "accumulator", writes_knobs=(), writes_topics=(TOPIC,), reads_topics=(TOPIC,)
                ),
            ),
        )


# --------------------------------------------------------------------------
# A knob write needs a target at the knob's level
# --------------------------------------------------------------------------


def test_scope_without_a_target_at_the_knob_level_is_rejected() -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("sleepy", T00_RF0, "node.sleep"),
            manifests=(plugin("node.sleep", writes_knobs=(NODE_SLEEP_KNOB,)),),
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["knob_id"] == NODE_SLEEP_KNOB
    assert error.details["target_level"] == "node"


def test_node_scope_cannot_write_a_global_knob() -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("global_ctl", T00, "global.inr"),
            manifests=(plugin("global.inr", writes_knobs=(GLOBAL_INR_KNOB,)),),
        )

    assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)


def test_subnet_knob_is_owned_per_subnet() -> None:
    plan = compile_arbitrated(
        bound("framing", ALPHA, "subnet.frame"),
        manifests=(plugin("subnet.frame", writes_knobs=(SUBNET_FRAME_KNOB,)),),
    )

    assert plan.scoped_knob_owners == {
        knob_owner_key(subnet_target_id("alpha"), SUBNET_FRAME_KNOB): "framing"
    }


def test_global_knob_is_owned_once_by_the_all_nodes_writer() -> None:
    plan = compile_arbitrated(
        bound("global_ctl", EVERYWHERE, "global.inr"),
        manifests=(plugin("global.inr", writes_knobs=(GLOBAL_INR_KNOB,)),),
    )

    assert plan.scoped_knob_owners == {
        knob_owner_key(GLOBAL_TARGET_ID, GLOBAL_INR_KNOB): "global_ctl"
    }


def test_control_policy_with_an_empty_scope_is_rejected() -> None:
    # An empty scope would silently schedule a controller that can never act.
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_arbitrated(
            bound("nowhere", ControlScope(), "observer"),
            manifests=(plugin("observer", writes_knobs=()),),
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "nowhere" in error.message
