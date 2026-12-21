"""Scenario Preset composition: strict ID-keyed override, explicit ``remove_ids``, file loading."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from wsim.compiler import compile_scenario, load_preset_file
from wsim.contracts import (
    BuildPlan,
    ControlScope,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    NodeProfile,
    NodeRole,
    PluginManifest,
    PresetMergeError,
    PresetRef,
    ResourceNotFoundError,
    ScenarioPreset,
    ScenarioSpec,
    SchemaValidationError,
)
from wsim.contracts.protocols import ArtifactStore

from .support import (
    DURATION_S,
    POWER_PLUGIN_ID,
    SYNTHETIC,
    TX_POWER_KNOB,
    MemoryStore,
    analyzer_binding,
    analyzer_manifest,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    interface,
    link,
    model,
    terminal_profile,
)

BASE = ("wsim.base", "1.0.0")
OVERRIDE = ("wsim.override", "1.0.0")
NODE_A = HeterogeneousNodeSpec(node_id="a", profile_id="terminal")
NODE_B = HeterogeneousNodeSpec(node_id="b", profile_id="relay")
FIRST = ("wsim.first", "1.0.0")
SECOND = ("wsim.second", "1.0.0")
MISSING = ("wsim.missing", "1.0.0")


def ref(key: tuple[str, str]) -> PresetRef:
    return PresetRef(preset_id=key[0], version=key[1])


def standalone_power_manifest() -> PluginManifest:
    """A power controller with no blackboard dependency (usable in isolation)."""
    return control_manifest(
        POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=(TX_POWER_KNOB,)
    )


PRESET_PLUGINS: dict[tuple[str, str], PluginManifest] = {
    ("analyzer.delivery_stats", "1.0.0"): analyzer_manifest(),
    (POWER_PLUGIN_ID, "1.0.0"): standalone_power_manifest(),
}


def base_preset() -> ScenarioPreset:
    """A bundle contributing profiles, a control binding, and a default analyzer."""
    return ScenarioPreset(
        preset_id=BASE[0],
        version=BASE[1],
        node_profiles={
            "terminal": terminal_profile(tx_power_dbm=15.0),
            "relay": NodeProfile(
                profile_id="relay",
                role=NodeRole.RELAY,
                mobility=model("mob.static.v1"),
                interfaces=(
                    interface("rf0", tx_power_dbm=22.0),
                    interface("rf1", (5.8e9, 40e6)),
                ),
            ),
        },
        plugin_bindings={
            "legacy_controller": control_binding(
                "legacy_controller", POWER_PLUGIN_ID, scope=ControlScope(node_ids=("b",))
            )
        },
        default_analyzers={"reporter": analyzer_binding("reporter")},
    )


def slim_relay() -> NodeProfile:
    """A wholesale replacement for ``relay``: one interface instead of two."""
    return NodeProfile(
        profile_id="relay",
        role=NodeRole.RELAY,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", tx_power_dbm=27.0),),
    )


def compose(
    *,
    profiles: dict[str, NodeProfile],
    nodes: dict[str, HeterogeneousNodeSpec],
    preset_refs: tuple[PresetRef, ...],
    remove_ids: Mapping[str, tuple[str, ...]] | None = None,
) -> ScenarioSpec:
    has_link = {"a", "b"} <= nodes.keys()
    return ScenarioSpec(
        scenario_id="preset-compose",
        duration_s=DURATION_S,
        preset_refs=preset_refs,
        environment=EnvironmentSpec(propagation=SYNTHETIC),
        node_profiles=profiles,
        nodes=nodes,
        logical_links={"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)}
        if has_link
        else {},
        remove_ids=dict(remove_ids or {}),
    )


def compile_spec(
    spec: ScenarioSpec,
    presets: Mapping[tuple[str, str], ScenarioPreset] | None = None,
    *,
    store: ArtifactStore | None = None,
) -> BuildPlan:
    return compile_scenario(
        spec, engine_manifest(), presets=presets, plugins=PRESET_PLUGINS, store=store
    )


# --------------------------------------------------------------------------
# ID-keyed merge / override
# --------------------------------------------------------------------------


def test_later_preset_and_scenario_override_definitions_wholesale_by_id() -> None:
    override = ScenarioPreset(
        preset_id=OVERRIDE[0],
        version=OVERRIDE[1],
        node_profiles={"relay": slim_relay()},
        plugin_bindings={
            "legacy_controller": control_binding(
                "legacy_controller", POWER_PLUGIN_ID, scope=ControlScope(node_ids=("a",))
            )
        },
    )
    presets = {BASE: base_preset(), OVERRIDE: override}
    spec = compose(
        profiles={"terminal": terminal_profile(tx_power_dbm=19.0)},
        nodes={"a": NODE_A, "b": NODE_B},
        preset_refs=(ref(BASE), ref(OVERRIDE)),
    )

    expanded = compile_spec(spec, presets).expanded_scenario

    # A later preset replaces the whole object: no field-level merge with the earlier relay.
    assert expanded.node_profiles["relay"] == slim_relay()
    assert len(expanded.node_profiles["relay"].interfaces) == 1
    # The scenario's own definition beats every preset.
    assert expanded.node_profiles["terminal"].interfaces[0].tx_power_dbm == 19.0
    assert expanded.plugin_bindings["legacy_controller"].scope == ControlScope(node_ids=("a",))
    # default_analyzers are PluginBindings and join the expanded binding namespace.
    assert expanded.plugin_bindings["reporter"] == analyzer_binding("reporter")
    assert set(expanded.node_profiles) == {"relay", "terminal"}


def test_preset_remove_ids_then_same_id_definition_is_a_full_replacement() -> None:
    override = ScenarioPreset(
        preset_id=OVERRIDE[0],
        version=OVERRIDE[1],
        node_profiles={"relay": slim_relay()},
        remove_ids={"node_profiles": ("relay",)},
    )
    spec = compose(
        profiles={},
        nodes={"b": NODE_B},
        preset_refs=(ref(BASE), ref(OVERRIDE)),
    )

    expanded = compile_spec(spec, {BASE: base_preset(), OVERRIDE: override}).expanded_scenario

    assert expanded.node_profiles["relay"] == slim_relay()


def test_scenario_remove_ids_prunes_preset_contributed_definitions() -> None:
    spec = compose(
        profiles={},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE),),
        remove_ids={
            "node_profiles": ("relay",),
            "plugin_bindings": ("legacy_controller", "reporter"),
        },
    )

    plan = compile_spec(spec, {BASE: base_preset()})

    expanded = plan.expanded_scenario
    assert set(expanded.node_profiles) == {"terminal"}
    assert expanded.plugin_bindings == {}
    assert plan.scoped_knob_owners == {}
    assert plan.resolved_plugins == ()
    # Removals are consumed: the expanded scenario is canonical and needs no presets.
    assert expanded.remove_ids == {}
    assert expanded.preset_refs == ()


@pytest.mark.parametrize(
    ("remove_ids", "section", "removed_id"),
    [
        ({"nodes": ("ghost",)}, "nodes", "ghost"),
        ({"plugin_bindings": ("ghost",)}, "plugin_bindings", "ghost"),
        ({"node_profiles": ("relay", "ghost")}, "node_profiles", "ghost"),
    ],
)
def test_removing_an_absent_id_is_a_preset_merge_error(
    remove_ids: dict[str, tuple[str, ...]], section: str, removed_id: str
) -> None:
    spec = compose(
        profiles={},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE),),
        remove_ids=remove_ids,
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, {BASE: base_preset()})

    error = assert_error(exc_info, "PRESET_MERGE_ERROR", 422)
    assert removed_id in error.message
    assert error.details["section"] == section
    assert error.details["id"] == removed_id


def test_removing_the_same_id_twice_across_presets_is_a_preset_merge_error() -> None:
    first = ScenarioPreset(
        preset_id="wsim.first", version="1.0.0", remove_ids={"node_profiles": ("relay",)}
    )
    second = ScenarioPreset(
        preset_id="wsim.second", version="1.0.0", remove_ids={"node_profiles": ("relay",)}
    )
    presets = {BASE: base_preset(), FIRST: first, SECOND: second}
    spec = compose(
        profiles={},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE), ref(FIRST), ref(SECOND)),
    )

    # The base preset contributes 'relay', the first preset removes it, the second cannot.
    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, presets)

    error = assert_error(exc_info, "PRESET_MERGE_ERROR", 422)
    assert "wsim.second" in error.message
    assert error.details == {"section": "node_profiles", "id": "relay"}


def test_removing_from_an_unknown_section_is_a_preset_merge_error() -> None:
    spec = compose(
        profiles={},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE),),
        remove_ids={"interfaces": ("rf0",)},
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, {BASE: base_preset()})

    assert "interfaces" in assert_error(exc_info, "PRESET_MERGE_ERROR", 422).message


def test_removing_an_id_only_the_scenario_itself_defines_is_a_preset_merge_error() -> None:
    # remove_ids prunes inherited state; it never deletes the scenario's own definitions.
    relay_only = ScenarioPreset(
        preset_id=BASE[0],
        version=BASE[1],
        node_profiles={"relay": slim_relay()},
    )
    spec = compose(
        profiles={"terminal": terminal_profile()},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE),),
        remove_ids={"node_profiles": ("terminal",)},
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, {BASE: relay_only})

    assert_error(exc_info, "PRESET_MERGE_ERROR", 422)


# --------------------------------------------------------------------------
# Broken bundles and unknown references
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        ScenarioPreset(
            preset_id="wsim.base", version="1.0.0", node_profiles={"term": terminal_profile()}
        ),
        ScenarioPreset(
            preset_id="wsim.base",
            version="1.0.0",
            plugin_bindings={"x": control_binding("y", POWER_PLUGIN_ID)},
        ),
        ScenarioPreset(
            preset_id="wsim.base",
            version="1.0.0",
            default_analyzers={"x": analyzer_binding("y")},
        ),
    ],
    ids=["node_profiles", "plugin_bindings", "default_analyzers"],
)
def test_preset_whose_mapping_key_differs_from_the_entry_id_is_rejected(
    broken: ScenarioPreset,
) -> None:
    spec = compose(
        profiles={"terminal": terminal_profile()},
        nodes={"a": NODE_A},
        preset_refs=(ref(BASE),),
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, {BASE: broken})

    assert_error(exc_info, "PRESET_MERGE_ERROR", 422)


def test_default_analyzer_colliding_with_a_preset_binding_instance_id_is_rejected() -> None:
    ambiguous = ScenarioPreset(
        preset_id=BASE[0],
        version=BASE[1],
        plugin_bindings={"reporter": control_binding("reporter", POWER_PLUGIN_ID)},
        default_analyzers={"reporter": analyzer_binding("reporter")},
    )
    spec = compose(
        profiles={"terminal": terminal_profile()}, nodes={"a": NODE_A}, preset_refs=(ref(BASE),)
    )

    with pytest.raises(PresetMergeError) as exc_info:
        compile_spec(spec, {BASE: ambiguous})

    error = assert_error(exc_info, "PRESET_MERGE_ERROR", 422)
    assert "reporter" in error.message


@pytest.mark.parametrize("via_store", [False, True], ids=["mapping", "store"])
def test_referencing_an_unknown_preset_is_a_resource_not_found(via_store: bool) -> None:
    spec = compose(profiles={}, nodes={"a": NODE_A}, preset_refs=(ref(MISSING),))

    with pytest.raises(ResourceNotFoundError) as exc_info:
        if via_store:
            compile_spec(spec, store=MemoryStore())
        else:
            compile_spec(spec, {BASE: base_preset()})

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details == {"preset_id": "wsim.missing", "version": "1.0.0"}


def test_default_analyzers_are_locked_but_never_scheduled_in_the_control_dag() -> None:
    spec = compose(profiles={}, nodes={"a": NODE_A, "b": NODE_B}, preset_refs=(ref(BASE),))

    plan = compile_spec(spec, {BASE: base_preset()})

    assert set(plan.expanded_scenario.plugin_bindings) == {"legacy_controller", "reporter"}
    assert [(locked.plugin_id, locked.kind.value) for locked in plan.resolved_plugins] == [
        ("analyzer.delivery_stats", "analyzer"),
        (POWER_PLUGIN_ID, "control_policy"),
    ]
    scheduled = {instance for slot in plan.control_dag for instance in slot.instance_ids}
    assert scheduled == {"legacy_controller"}


def test_preset_fetched_from_the_store_composes_like_an_injected_one(tmp_path: Path) -> None:
    loaded = load_preset_file(write_bundle(tmp_path, "base.yaml", BASE_YAML))
    spec = compose(profiles={}, nodes={"a": NODE_A}, preset_refs=(ref(BASE),))

    from_store = compile_spec(spec, store=MemoryStore(presets={BASE: loaded}))
    injected = compile_spec(spec, {BASE: loaded})

    assert from_store == injected
    assert from_store.expanded_scenario.node_profiles["terminal"].interfaces[0].tx_power_dbm == 15.0


# --------------------------------------------------------------------------
# load_preset_file
# --------------------------------------------------------------------------

TERMINAL_PROFILE_DOCUMENT: dict[str, Any] = {
    "profile_id": "terminal",
    "role": "terminal",
    "mobility": {"type": "mob.static.v1", "version": "1.0.0"},
    "interfaces": [
        {
            "interface_id": "rf0",
            "band_center_hz": 2.4e9,
            "bandwidth_hz": 2.0e7,
            "tx_power_dbm": 15.0,
            "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0"},
            "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0"},
        }
    ],
}
BASE_YAML = """\
preset_id: wsim.base
version: 1.0.0
node_profiles:
  terminal:
    profile_id: terminal
    role: terminal
    mobility: {type: mob.static.v1, version: 1.0.0}
    interfaces:
      - interface_id: rf0
        band_center_hz: 2400000000.0
        bandwidth_hz: 20000000.0
        tx_power_dbm: 15.0
        antenna: {type: ant.isotropic.v1, version: 1.0.0}
        protocol_stack: {type: mac.tdma.v1, version: 1.0.0}
"""


def write_bundle(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def expected_base_preset() -> ScenarioPreset:
    return ScenarioPreset(
        preset_id="wsim.base",
        version="1.0.0",
        node_profiles={"terminal": terminal_profile(tx_power_dbm=15.0)},
    )


def test_load_preset_file_reads_equivalent_yaml_and_json_bundles(tmp_path: Path) -> None:
    json_text = json.dumps(
        {
            "preset_id": "wsim.base",
            "version": "1.0.0",
            "node_profiles": {"terminal": TERMINAL_PROFILE_DOCUMENT},
        }
    )

    from_yaml = load_preset_file(write_bundle(tmp_path, "base.yaml", BASE_YAML))
    from_json = load_preset_file(write_bundle(tmp_path, "base.json", json_text))

    assert from_yaml == from_json == expected_base_preset()


def test_loaded_preset_compiles_through_seam_s1(tmp_path: Path) -> None:
    loaded = load_preset_file(write_bundle(tmp_path, "base.yaml", BASE_YAML))
    spec = compose(profiles={}, nodes={"a": NODE_A}, preset_refs=(ref(BASE),))

    expanded = compile_spec(spec, {("wsim.base", "1.0.0"): loaded}).expanded_scenario

    assert expanded.node_profiles == {"terminal": expected_base_preset().node_profiles["terminal"]}


def test_load_preset_file_rejects_malformed_yaml(tmp_path: Path) -> None:
    path = write_bundle(tmp_path, "broken.yaml", "preset_id: [unclosed\nversion: 1.0.0\n")

    with pytest.raises(SchemaValidationError) as exc_info:
        load_preset_file(path)

    assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)


def test_load_preset_file_rejects_schema_invalid_documents(tmp_path: Path) -> None:
    document = {
        "preset_id": "wsim.base",
        "version": "1.0.0",
        "node_profiles": {"terminal": {**TERMINAL_PROFILE_DOCUMENT, "role": "not-a-role"}},
    }
    path = write_bundle(tmp_path, "invalid.json", json.dumps(document))

    with pytest.raises(SchemaValidationError) as exc_info:
        load_preset_file(path)

    error = assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)
    assert "role" in error.message


def test_load_preset_file_rejects_values_the_json_schema_disallows(tmp_path: Path) -> None:
    # Pydantic alone would coerce the string "100" to 100.0; the frozen JSON Schema must not.
    document = {
        "preset_id": "wsim.base",
        "version": "1.0.0",
        "plugin_bindings": {
            "ctl": {
                "instance_id": "ctl",
                "plugin_id": "spectrum.power_control",
                "plugin_version": "1.0.0",
                "trigger": {"kind": "periodic", "interval_ms": "100"},
            }
        },
    }
    path = write_bundle(tmp_path, "coerced.json", json.dumps(document))

    with pytest.raises(SchemaValidationError) as exc_info:
        load_preset_file(path)

    assert "interval_ms" in assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400).message


def test_load_preset_file_rejects_non_mapping_documents(tmp_path: Path) -> None:
    path = write_bundle(tmp_path, "list.json", '["wsim.base", "1.0.0"]')

    with pytest.raises(SchemaValidationError) as exc_info:
        load_preset_file(path)

    assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)


def test_load_preset_file_rejects_unsupported_extensions(tmp_path: Path) -> None:
    path = write_bundle(tmp_path, "base.toml", 'preset_id = "wsim.base"\nversion = "1.0.0"\n')

    with pytest.raises(SchemaValidationError) as exc_info:
        load_preset_file(path)

    assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)


def test_load_preset_file_reports_missing_files_as_not_found(tmp_path: Path) -> None:
    with pytest.raises(ResourceNotFoundError) as exc_info:
        load_preset_file(tmp_path / "absent.yaml")

    assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
