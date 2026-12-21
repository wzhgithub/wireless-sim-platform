"""Seam S1 happy path: 64 heterogeneous nodes, preset inheritance, cross-stage blackboard."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import jsonschema
import pytest

from wsim.compiler import (
    DEFAULT_CONTROL_BACKBONE,
    GLOBAL_TARGET_ID,
    blackboard_owner_key,
    compile_scenario,
    interface_target_id,
    knob_owner_key,
    node_target_id,
    subnet_target_id,
)
from wsim.contracts import (
    ConfidenceLevel,
    NodeRole,
    PluginKind,
    ScenarioSpec,
    sha256_canonical,
)

from .support import (
    BACKBONE_PRESET_ID,
    BACKBONE_PRESET_VERSION,
    INTERFACE_COUNT,
    LINK_COUNT,
    N_NODES,
    OCCUPANCY_TOPIC,
    SUBNETS,
    TX_POWER_KNOB,
    backbone_preset,
    compile_happy,
    engine_manifest,
    happy_plugins,
    happy_scenario,
    shuffled_copy,
)

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _live_interfaces(spec: ScenarioSpec) -> set[str]:
    return {
        interface_target_id(node_id, interface.interface_id)
        for node_id, node in spec.nodes.items()
        for interface in spec.node_profiles[node.profile_id].interfaces
    }


def test_happy_path_compiles_64_nodes_with_preset_inheritance_and_blackboard_handoff() -> None:
    plan = compile_happy()
    expanded = plan.expanded_scenario

    # ≥ 64 heterogeneous nodes and ~2N logical links under pure PHYSICAL_MODEL.
    assert len(expanded.nodes) == N_NODES == 64
    roles = {expanded.node_profiles[node.profile_id].role for node in expanded.nodes.values()}
    assert roles == {
        NodeRole.TERMINAL,
        NodeRole.RELAY,
        NodeRole.GATEWAY,
        NodeRole.PASSIVE_MONITOR,
        NodeRole.JAMMER,
    }
    assert len(expanded.logical_links) == LINK_COUNT
    assert abs(len(expanded.logical_links) - 2 * N_NODES) <= 8

    # Scenario Preset inheritance, with the scenario's own ID-keyed override winning.
    preset = backbone_preset()
    assert expanded.preset_refs == ()
    assert expanded.node_profiles["relay"] == preset.node_profiles["relay"]
    assert expanded.node_profiles["terminal"] != preset.node_profiles["terminal"]
    assert expanded.node_profiles["terminal"].interfaces[0].tx_power_dbm == 21.0
    assert set(expanded.node_profiles) == {"gateway", "jammer", "monitor", "relay", "terminal"}

    # Every referenced plugin is locked by its canonical manifest digest.
    assert [(locked.plugin_id, locked.kind) for locked in plan.resolved_plugins] == [
        ("spectrum.power_control", PluginKind.CONTROL_POLICY),
        ("spectrum.sensing", PluginKind.CONTROL_POLICY),
    ]
    assert {locked.manifest_sha256 for locked in plan.resolved_plugins} == {
        sha256_canonical(manifest) for manifest in happy_plugins().values()
    }
    assert plan.engine_capability_api == "1.0.0"

    # sensing → spectrum_control handoff sits on the canonical backbone.
    assert [slot.stage_name for slot in plan.control_dag] == list(DEFAULT_CONTROL_BACKBONE)
    assert {slot.stage_name: slot.instance_ids for slot in plan.control_dag} == {
        "sensing": ("sensing",),
        "spectrum_control": ("power_control",),
        "resource_schedule": (),
        "routing": (),
    }

    # The sensing plugin is the single writer of its topic over its whole scope closure.
    all_targets = (
        {GLOBAL_TARGET_ID}
        | {subnet_target_id(subnet) for subnet in SUBNETS}
        | {node_target_id(node_id) for node_id in expanded.nodes}
        | _live_interfaces(expanded)
    )
    assert len(all_targets) == 1 + len(SUBNETS) + N_NODES + INTERFACE_COUNT
    assert plan.scoped_blackboard_owners == {
        blackboard_owner_key(target, OCCUPANCY_TOPIC): "sensing" for target in all_targets
    }

    # The power controller owns the transmit-power knob on every mounted Radio Interface.
    assert plan.scoped_knob_owners == {
        knob_owner_key(target, TX_POWER_KNOB): "power_control"
        for target in _live_interfaces(expanded)
    }
    assert len(plan.scoped_knob_owners) == INTERFACE_COUNT == 70

    # Pure physical models, no data and no materialized input: model assumption.
    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    assert plan.resolved_assets == ()
    assert plan.materialized_irs == ()


def test_creation_order_assembles_profiles_then_nodes_interfaces_then_relations() -> None:
    plan = compile_happy()
    expanded = plan.expanded_scenario
    order = plan.creation_order

    kinds = [entry.split(":", maxsplit=1)[0] for entry in order]
    phase_order = [
        "node_profile",
        "node",
        "interface",
        "logical_link",
        "traffic_flow",
        "jammer",
        "fault",
    ]
    assert [kind for kind in dict.fromkeys(kinds)] == phase_order

    used_profiles = sorted({node.profile_id for node in expanded.nodes.values()})
    assert order[: len(used_profiles)] == tuple(f"node_profile:{p}" for p in used_profiles)
    counts = Counter(kinds)
    assert counts["node_profile"] == 5
    assert counts["node"] == 64
    assert counts["interface"] == INTERFACE_COUNT
    assert counts["logical_link"] == LINK_COUNT == len(expanded.logical_links)
    assert counts["traffic_flow"] == len(expanded.traffic_flows) == 8
    assert counts["jammer"] == len(expanded.jammers) == 1
    assert counts["fault"] == len(expanded.faults) == 1
    assert "logical_link:access-t00" in order
    assert "jammer:wideband-j0" in order
    assert "fault:relay-r1-offline" in order
    # Every relation id appears exactly once.
    listed_links = [entry.split(":", 1)[1] for entry in order if entry.startswith("logical_link:")]
    assert listed_links == sorted(expanded.logical_links)


def test_digests_are_canonical_sha256_of_the_expanded_scenario() -> None:
    plan = compile_happy()
    assert plan.scenario_canonical_digest == sha256_canonical(plan.expanded_scenario)
    assert SHA256_HEX.fullmatch(plan.build_plan_digest)
    assert plan.build_plan_digest != plan.scenario_canonical_digest


def test_build_plan_and_expanded_scenario_conform_to_frozen_json_schemas() -> None:
    plan = compile_happy()
    plan_schema = json.loads((SCHEMAS_DIR / "build_plan.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(plan.model_dump(mode="json"), plan_schema)
    spec_schema = json.loads(
        (SCHEMAS_DIR / "scenario_spec.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(plan.expanded_scenario.model_dump(mode="json"), spec_schema)


@pytest.mark.parametrize("seed", [1, 7, 42, 902, 31337])
def test_recompile_with_shuffled_input_keys_is_identical(seed: int) -> None:
    reference = compile_happy()

    original = happy_scenario()
    shuffled = shuffled_copy(original, seed)
    # The shuffle must really have changed serialisation order, or the check is vacuous.
    assert shuffled.model_dump_json() != original.model_dump_json()
    plugins = dict(reversed(list(happy_plugins().items())))
    presets = {(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()}

    plan = compile_scenario(shuffled, engine_manifest(), presets=presets, plugins=plugins)

    assert plan == reference
    assert plan.scenario_canonical_digest == reference.scenario_canonical_digest
    assert plan.build_plan_digest == reference.build_plan_digest


def test_expanded_scenario_is_self_contained_and_recompiles_identically() -> None:
    plan = compile_happy()

    recompiled = compile_scenario(
        plan.expanded_scenario, engine_manifest(), plugins=happy_plugins()
    )

    assert recompiled == plan


_DIGEST_PROBE = """
from tests.test_compiler.support import (
    BACKBONE_PRESET_ID,
    BACKBONE_PRESET_VERSION,
    backbone_preset,
    engine_manifest,
    happy_plugins,
    happy_scenario,
)
from wsim.compiler import compile_scenario

plan = compile_scenario(
    happy_scenario(),
    engine_manifest(),
    presets={(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()},
    plugins=happy_plugins(),
)
print(plan.scenario_canonical_digest, plan.build_plan_digest)
"""


@pytest.mark.parametrize("hash_seed", ["1", "987654321"])
def test_digests_are_identical_across_processes_with_different_hash_seeds(hash_seed: str) -> None:
    # Python randomises string hashing per process: any reliance on set iteration order would
    # only ever show up between two runs, never between two calls in the same interpreter.
    repo_root = Path(__file__).resolve().parents[2]
    environment = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(repo_root)}

    completed = subprocess.run(
        [sys.executable, "-c", _DIGEST_PROBE],
        capture_output=True,
        text=True,
        check=True,
        cwd=repo_root,
        env=environment,
    )

    reference = compile_happy()
    assert completed.stdout.split() == [
        reference.scenario_canonical_digest,
        reference.build_plan_digest,
    ]
