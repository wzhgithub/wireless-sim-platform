"""Structural invariants of nodes, Radio Interfaces, links, flows, jammers and faults (Seam S1)."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    FaultSpec,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    JammerSpec,
    LinkRole,
    NodeProfile,
    NodeRole,
    PrimitiveCategory,
    PrimitiveSchema,
    ScenarioSpec,
    SemanticValidationError,
    TrafficFlowSpec,
)

from .support import (
    DURATION_S,
    POWER_PLUGIN_ID,
    SYNTHETIC,
    TX_POWER_KNOB,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    interface,
    link,
    model,
    terminal_profile,
    with_bindings,
)

NODE_A = HeterogeneousNodeSpec(node_id="a", profile_id="terminal")
NODE_B = HeterogeneousNodeSpec(node_id="b", profile_id="terminal")


def pair_scenario(**overrides: Any) -> ScenarioSpec:
    """Two terminals linked ``a → b``; any section can be replaced through ``overrides``."""
    sections: dict[str, Any] = {
        "environment": EnvironmentSpec(propagation=SYNTHETIC),
        "node_profiles": {"terminal": terminal_profile()},
        "nodes": {"a": NODE_A, "b": NODE_B},
        "logical_links": {"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)},
    }
    sections.update(overrides)
    return ScenarioSpec(scenario_id="structure", duration_s=DURATION_S, **sections)


def compile_expect_violation(spec: ScenarioSpec) -> SemanticValidationError:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(spec, engine_manifest(extra_primitives=ENGINE_PRIMITIVES))
    return assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)


def _primitive(primitive_id: str, category: PrimitiveCategory) -> PrimitiveSchema:
    return PrimitiveSchema(
        primitive_id=primitive_id,
        category=category,
        version="1.0.0",
        params_json_schema={"type": "object"},
    )


PHY_STACK = _primitive("phy.ofdm.v1", PrimitiveCategory.PHY)
EXTRA_MACS = (
    _primitive("mac.rx_tx.v1", PrimitiveCategory.MAC),  # names its receiver explicitly
    _primitive("mac.no_rx.v1", PrimitiveCategory.MAC),  # states it has no receiver
)
ENGINE_PRIMITIVES = (PHY_STACK, *EXTRA_MACS)
#: The MAC by which a station grants the blocks of its uplink, and by which the terminals it
#: serves wait for its grants.
UL_GRANT = "mac.ul_grant.v1"
GRANTING_PRIMITIVES = (*ENGINE_PRIMITIVES, _primitive(UL_GRANT, PrimitiveCategory.MAC))


def single_interface_profile(
    profile_id: str, role: NodeRole, **interface_kwargs: Any
) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", **interface_kwargs),),
    )


# --------------------------------------------------------------------------
# Radio Interface protocol stacks
# --------------------------------------------------------------------------


def test_conflicting_macs_on_one_interface_are_rejected() -> None:
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", extra_stacks=(model("mac.tx_only.v1"),)),),
    )

    error = compile_expect_violation(pair_scenario(node_profiles={"terminal": profile}))

    assert "mac.tdma.v1" in error.message
    assert "mac.tx_only.v1" in error.message
    assert "rf0" in error.message


def test_extra_stacks_that_are_not_macs_do_not_conflict() -> None:
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", extra_stacks=(model("phy.ofdm.v1"),)),),
    )

    plan = compile_scenario(
        pair_scenario(node_profiles={"terminal": profile}),
        engine_manifest(extra_primitives=ENGINE_PRIMITIVES),
    )

    assert plan.expanded_scenario.node_profiles["terminal"].interfaces[0].extra_protocol_stacks == (
        model("phy.ofdm.v1"),
    )


@pytest.mark.parametrize(
    "stack",
    [model("mac.tdma.v1"), model("mac.rx_tx.v1")],
    ids=["tdma", "explicit-rx"],
)
def test_jammer_node_mounting_a_receive_capable_mac_is_rejected(stack: Any) -> None:
    """A general MAC and one that names its receiver are both forbidden on a JAMMER node."""

    profile = single_interface_profile("jammer", NodeRole.JAMMER, stack=stack.type)
    nodes = {
        "a": NODE_A,
        "b": NODE_B,
        "red": HeterogeneousNodeSpec(node_id="red", profile_id="jammer"),
    }

    error = compile_expect_violation(
        pair_scenario(
            node_profiles={"terminal": terminal_profile(), "jammer": profile}, nodes=nodes
        )
    )

    assert "JAMMER" in error.message
    assert stack.type in error.message


def test_jammer_node_mounting_a_transmit_only_mac_compiles() -> None:
    profile = single_interface_profile("jammer", NodeRole.JAMMER, stack="mac.tx_only.v1")
    nodes = {"red": HeterogeneousNodeSpec(node_id="red", profile_id="jammer")}
    jammers = {
        "red": JammerSpec(
            jammer_id="red", node_id="red", interface_id="rf0", waveform=model("jam.wideband.v1")
        )
    }

    plan = compile_scenario(
        pair_scenario(
            node_profiles={"jammer": profile}, nodes=nodes, logical_links={}, jammers=jammers
        ),
        engine_manifest(),
    )

    assert plan.creation_order == (
        "node_profile:jammer",
        "node:red",
        "interface:red:rf0",
        "jammer:red",
    )


def test_duplicate_radio_interface_id_inside_a_profile_is_rejected() -> None:
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0"), interface("rf0", tx_power_dbm=25.0)),
    )

    error = compile_expect_violation(pair_scenario(node_profiles={"terminal": profile}))

    assert "rf0" in error.message


def granted_uplink_scenario(
    *,
    station_stack: str = UL_GRANT,
    terminal_stack: str = UL_GRANT,
    station_role: NodeRole = NodeRole.GATEWAY,
) -> ScenarioSpec:
    """A station linked from one terminal by an access link, each mounting the MAC named."""
    return pair_scenario(
        node_profiles={
            "station": single_interface_profile("station", station_role, stack=station_stack),
            "terminal": single_interface_profile(
                "terminal", NodeRole.TERMINAL, stack=terminal_stack
            ),
        },
        nodes={
            "station": HeterogeneousNodeSpec(node_id="station", profile_id="station"),
            "terminal": HeterogeneousNodeSpec(node_id="terminal", profile_id="terminal"),
        },
        logical_links={"up": link("up", "terminal", "rf0", "station", "rf0", LinkRole.ACCESS)},
    )


def test_a_station_that_grants_the_uplink_and_its_terminals_mount_the_same_mac() -> None:
    """``mac.ul_grant.v1`` is mounted at both ends of a link or at neither. A terminal that
    mounts it transmits only with a grant, so it must send to a station that grants them; and a
    station that grants them must not be sent to by a terminal that transmits by its own
    schedule, which would speak over the grants."""
    compile_scenario(
        granted_uplink_scenario(), engine_manifest(extra_primitives=GRANTING_PRIMITIVES)
    )

    for station_stack, terminal_stack in (("mac.tdma.v1", UL_GRANT), (UL_GRANT, "mac.tdma.v1")):
        with pytest.raises(SemanticValidationError) as exc_info:
            compile_scenario(
                granted_uplink_scenario(station_stack=station_stack, terminal_stack=terminal_stack),
                engine_manifest(extra_primitives=GRANTING_PRIMITIVES),
            )
        error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)

        assert UL_GRANT in error.message
        assert "'station/rf0'" in error.message and "'terminal/rf0'" in error.message


def test_a_terminal_that_waits_for_grants_cannot_send_to_another_terminal() -> None:
    """Both ends mount ``mac.ul_grant.v1``, but the one that waits for a grant would wait for
    ever: the other is a terminal too, and grants nothing."""
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(
            granted_uplink_scenario(station_role=NodeRole.TERMINAL),
            engine_manifest(extra_primitives=GRANTING_PRIMITIVES),
        )
    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)

    assert "'terminal/rf0'" in error.message and "'station/rf0'" in error.message


# --------------------------------------------------------------------------
# Multi-subnet relays and gateways
# --------------------------------------------------------------------------


@pytest.mark.parametrize("role", [NodeRole.RELAY, NodeRole.GATEWAY])
def test_multi_subnet_relay_or_gateway_with_a_single_interface_is_rejected(role: NodeRole) -> None:
    profile = single_interface_profile("backhaul", role)
    nodes = {
        "a": NODE_A,
        "r": HeterogeneousNodeSpec(
            node_id="r", profile_id="backhaul", subnet_ids=("alpha", "bravo")
        ),
    }

    error = compile_expect_violation(
        pair_scenario(
            node_profiles={"terminal": terminal_profile(), "backhaul": profile},
            nodes=nodes,
            logical_links={"ar": link("ar", "a", "rf0", "r", "rf0", LinkRole.RELAY)},
        )
    )

    assert "r" in error.message
    assert role.value in error.message


@pytest.mark.parametrize(
    ("role", "subnet_ids"),
    [
        (NodeRole.RELAY, ("alpha",)),
        (NodeRole.GATEWAY, ("alpha",)),
        (NodeRole.TERMINAL, ("alpha", "bravo")),
        (NodeRole.PASSIVE_MONITOR, ("alpha", "bravo")),
    ],
    ids=[
        "single-subnet-relay",
        "single-subnet-gateway",
        "multi-subnet-terminal",
        "multi-subnet-monitor",
    ],
)
def test_single_interface_is_only_forbidden_for_multi_subnet_relays_and_gateways(
    role: NodeRole, subnet_ids: tuple[str, ...]
) -> None:
    profile = single_interface_profile("role-under-test", role)
    nodes = {
        "n": HeterogeneousNodeSpec(node_id="n", profile_id="role-under-test", subnet_ids=subnet_ids)
    }

    compile_scenario(
        pair_scenario(node_profiles={"role-under-test": profile}, nodes=nodes, logical_links={}),
        engine_manifest(),
    )


# --------------------------------------------------------------------------
# Endpoints must exist
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "offender"),
    [
        (lambda value: value.model_copy(update={"src_node_id": "ghost"}), "ghost"),
        (lambda value: value.model_copy(update={"dst_node_id": "ghost"}), "ghost"),
        (lambda value: value.model_copy(update={"src_interface_id": "rf9"}), "rf9"),
        (lambda value: value.model_copy(update={"dst_interface_id": "rf9"}), "rf9"),
    ],
    ids=["src-node", "dst-node", "src-interface", "dst-interface"],
)
def test_logical_link_with_a_nonexistent_endpoint_is_rejected(mutate: Any, offender: str) -> None:
    links = {"ab": mutate(link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS))}

    error = compile_expect_violation(pair_scenario(logical_links=links))

    assert "ab" in error.message
    assert offender in error.message


def test_logical_link_connecting_a_radio_interface_to_itself_is_rejected() -> None:
    links = {"aa": link("aa", "a", "rf0", "a", "rf0", LinkRole.ACCESS)}

    error = compile_expect_violation(pair_scenario(logical_links=links))

    assert "aa" in error.message


@pytest.mark.parametrize("side", ["src", "dst"])
def test_traffic_flow_with_a_nonexistent_endpoint_is_rejected(side: str) -> None:
    flow = TrafficFlowSpec(
        flow_id="f",
        src_node_id="ghost" if side == "src" else "a",
        dst_node_id="ghost" if side == "dst" else "b",
        model=model("traffic.cbr.v1", rate_pps=10.0),
        start_s=0.0,
        stop_s=DURATION_S,
    )

    error = compile_expect_violation(pair_scenario(traffic_flows={"f": flow}))

    assert "'f'" in error.message
    assert "ghost" in error.message


@pytest.mark.parametrize(
    ("mutate", "offender"),
    [
        (lambda value: value.model_copy(update={"node_id": "ghost"}), "ghost"),
        (lambda value: value.model_copy(update={"interface_id": "rf9"}), "rf9"),
    ],
    ids=["node", "interface"],
)
def test_jammer_with_a_nonexistent_endpoint_is_rejected(mutate: Any, offender: str) -> None:
    jammer = JammerSpec(
        jammer_id="j", node_id="a", interface_id="rf0", waveform=model("jam.wideband.v1")
    )
    jammers = {"j": mutate(jammer)}

    error = compile_expect_violation(pair_scenario(jammers=jammers))

    assert "'j'" in error.message
    assert offender in error.message


@pytest.mark.parametrize(
    "scope",
    [
        ControlScope(node_ids=("ghost",)),
        ControlScope(interface_refs=(InterfaceTargetRef(node_id="a", interface_id="rf9"),)),
        ControlScope(interface_refs=(InterfaceTargetRef(node_id="ghost", interface_id="rf0"),)),
        ControlScope(subnet_ids=("ghost",)),
    ],
    ids=["node", "interface", "interface-of-unknown-node", "subnet"],
)
def test_fault_scope_targeting_a_nonexistent_entity_is_rejected(scope: ControlScope) -> None:
    faults = {"f": FaultSpec(fault_id="f", target_scope=scope, rule=model("fault.permanent.v1"))}

    error = compile_expect_violation(pair_scenario(faults=faults))

    assert "'f'" in error.message
    assert "ghost" in error.message or "rf9" in error.message


@pytest.mark.parametrize(
    "scope",
    [
        ControlScope(node_ids=("ghost",)),
        ControlScope(interface_refs=(InterfaceTargetRef(node_id="ghost", interface_id="rf0"),)),
        ControlScope(subnet_ids=("ghost",)),
    ],
    ids=["node", "interface", "subnet"],
)
def test_control_scope_targeting_a_nonexistent_entity_is_rejected(scope: ControlScope) -> None:
    manifest = control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=(TX_POWER_KNOB,)
    )
    binding = control_binding("power_control", POWER_PLUGIN_ID, scope=scope)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(
            with_bindings(pair_scenario(), binding),
            engine_manifest(),
            plugins={(POWER_PLUGIN_ID, "1.0.0"): manifest},
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "power_control" in error.message
    assert "ghost" in error.message


def test_role_selectors_are_filters_and_may_match_nothing() -> None:
    faults = {
        "jammer-offline": FaultSpec(
            fault_id="jammer-offline",
            target_scope=ControlScope(roles=(NodeRole.JAMMER,)),
            rule=model("fault.permanent.v1"),
        )
    }

    plan = compile_scenario(pair_scenario(faults=faults), engine_manifest())

    assert set(plan.expanded_scenario.faults) == {"jammer-offline"}


def test_node_referencing_an_unknown_profile_is_rejected() -> None:
    nodes = {"a": NODE_A, "b": HeterogeneousNodeSpec(node_id="b", profile_id="ghost")}

    error = compile_expect_violation(pair_scenario(nodes=nodes))

    assert "'b'" in error.message
    assert "ghost" in error.message


@pytest.mark.parametrize(
    "section",
    ["node_profiles", "nodes", "logical_links", "traffic_flows", "jammers", "faults"],
)
def test_mapping_key_that_differs_from_the_entry_id_is_rejected(section: str) -> None:
    entries: dict[str, Any] = {
        "node_profiles": {"terminal": terminal_profile()},
        "nodes": {"a": NODE_A},
        "logical_links": {"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)},
        "traffic_flows": {
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id="a",
                dst_node_id="b",
                model=model("traffic.cbr.v1", rate_pps=10.0),
                start_s=0.0,
                stop_s=DURATION_S,
            )
        },
        "jammers": {
            "j": JammerSpec(
                jammer_id="j", node_id="a", interface_id="rf0", waveform=model("jam.wideband.v1")
            )
        },
        "faults": {
            "f": FaultSpec(
                fault_id="f", target_scope=ControlScope(), rule=model("fault.permanent.v1")
            )
        },
    }
    mislabeled = {"mislabeled": entries[section][next(iter(entries[section]))]}

    error = compile_expect_violation(pair_scenario(**{section: mislabeled}))

    assert section in error.message
    assert "mislabeled" in error.message
