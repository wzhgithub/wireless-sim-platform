"""The Engine Capability Manifest: the bundled golden manifest, and how an adapter finds one."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from wsim.compiler import compile_scenario, load_preset_file
from wsim.contracts import (
    ApplyBoundary,
    ControlExecutionMode,
    ControlScope,
    EngineCapabilityManifest,
    EngineExecutionError,
    FaultSpec,
    JammerSpec,
    KnobTargetLevel,
    NodeRole,
    PluginBinding,
    PluginKind,
    PluginManifest,
    ResourceNotFoundError,
    SchemaValidationError,
    StagePlacement,
    TriggerKind,
    TriggerPolicy,
)
from wsim.engine_ns3 import Ns3BackendConfig, Ns3EngineAdapter, load_bundled_capability_manifest
from wsim.engine_ns3.manifest import (
    BUNDLED_MANIFEST_PATH,
    export_capability_manifest,
    load_capability_manifest,
)

from . import support

SCHEMA_PATH = support.REPO_ROOT / "schemas" / "engine_capability_manifest.schema.json"
PRESETS_DIR = support.REPO_ROOT / "presets_examples"
IR_VERSIONS = {
    "antenna_gain_grid": "1.0",
    "channel_trace_tensor": "1.0",
    "discrete_event_stream": "1.0",
    "per_lookup_table": "1.0",
}
MEMBER_NAMES = frozenset(
    {
        "cpu_arch",
        "engine_capability_api",
        "knobs",
        "ns3_baseline_id",
        "observables",
        "primitives",
        "supported_ir_versions",
    }
)

#: What the reference engine build promises. The bundled manifest is the platform's contract with
#: its presets and plugins, so its content is asserted directly rather than read back from itself.
GOLDEN_PRIMITIVES = frozenset(
    {
        "ant.isotropic.v1",
        "fault.permanent.v1",
        "jam.wideband.v1",
        "mac.csma.v1",
        "mac.tdma.v1",
        "mac.tx_only.v1",
        "mob.static.v1",
        "prop.log_distance.v1",
        "prop.passthrough.v1",
        "traffic.cbr.v1",
    }
)
GOLDEN_KNOBS = {
    "global.min_i_over_n_db": (
        KnobTargetLevel.GLOBAL,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        "interference_graph",
    ),
    "node.sleep": (KnobTargetLevel.NODE, ApplyBoundary.NEXT_FRAME_BOUNDARY, "logical_graph"),
    "radio.center_freq_hz": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        "interference_graph",
    ),
    "radio.tx_power_dbm": (
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        "interference_graph",
    ),
    "subnet.frame_duration_s": (
        KnobTargetLevel.SUBNET,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        "logical_graph",
    ),
}
GOLDEN_OBSERVABLES = frozenset({"interference_dbm", "queue_depth", "sinr_db"})


def bundled_document() -> dict[str, Any]:
    document = json.loads(BUNDLED_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def mutated(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """The bundled manifest with one deliberate defect applied to a copy."""
    document = bundled_document()
    change(document)
    return document


def set_member(name: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def apply(document: dict[str, Any]) -> None:
        document[name] = value

    return apply


def duplicate_first_primitive(document: dict[str, Any]) -> None:
    document["primitives"].append({**document["primitives"][0], "category": "mobility"})


def duplicate_first_knob(document: dict[str, Any]) -> None:
    document["knobs"].append({**document["knobs"][0], "apply_boundary": "next_frame_boundary"})


INVALID_DOCUMENTS: dict[str, Any] = {
    "not an object": ["manifest"],
    "missing primitives": mutated(lambda document: document.pop("primitives")),
    "unknown cpu arch": mutated(set_member("cpu_arch", "linux/riscv64")),
    "unknown member": mutated(set_member("surprise", True)),
    "capability api is not a version": mutated(set_member("engine_capability_api", "one")),
    "unknown IR kind": mutated(set_member("supported_ir_versions", {"hdf5_tensor": "1.0"})),
    "primitive declared twice with different content": mutated(duplicate_first_primitive),
    "knob declared twice with different content": mutated(duplicate_first_knob),
}


# --------------------------------------------------------------------------
# the bundled golden manifest
# --------------------------------------------------------------------------


def test_bundled_manifest_validates_against_the_frozen_schema_and_model() -> None:
    document = bundled_document()
    jsonschema.validate(document, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    manifest = load_capability_manifest(document, source="engine/capability_manifest.json")
    assert isinstance(manifest, EngineCapabilityManifest)
    assert manifest == load_bundled_capability_manifest()


def test_bundled_manifest_is_the_contract_the_platform_relies_on() -> None:
    document = bundled_document()
    assert set(document) == MEMBER_NAMES
    assert {primitive["primitive_id"] for primitive in document["primitives"]} == GOLDEN_PRIMITIVES
    assert {knob["knob_id"] for knob in document["knobs"]} == set(GOLDEN_KNOBS)
    assert set(document["observables"]) == GOLDEN_OBSERVABLES
    assert document["supported_ir_versions"] == IR_VERSIONS
    assert document["engine_capability_api"] == "1.0.0"
    assert document["ns3_baseline_id"].startswith("ns3-3.43")
    assert document["cpu_arch"] in {"linux/amd64", "linux/arm64"}


def test_every_primitive_publishes_a_closed_parameter_schema() -> None:
    for primitive in load_bundled_capability_manifest().primitives:
        schema = primitive.params_json_schema
        assert schema["type"] == "object", primitive.primitive_id
        assert schema["additionalProperties"] is False, primitive.primitive_id
        assert set(schema.get("required", ())) <= set(schema.get("properties", {}))


@pytest.mark.parametrize("knob_id", sorted(GOLDEN_KNOBS))
def test_every_knob_declares_where_it_applies_and_what_it_dirties(knob_id: str) -> None:
    level, boundary, dirty = GOLDEN_KNOBS[knob_id]
    knobs = {knob.knob_id: knob for knob in load_bundled_capability_manifest().knobs}
    knob = knobs[knob_id]
    assert knob.target_level is level
    assert knob.apply_boundary is boundary
    assert dirty in {graph.value for graph in knob.dirty_graphs}
    assert knob.value_json_schema["type"] in {"number", "boolean"}


@pytest.mark.parametrize("defect", sorted(INVALID_DOCUMENTS))
def test_invalid_manifests_are_refused_as_schema_errors(defect: str) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        load_capability_manifest(INVALID_DOCUMENTS[defect], source="a defective engine")
    assert refused.value.http_status == 400
    assert refused.value.error_code == "SCHEMA_VALIDATION_ERROR"


# --------------------------------------------------------------------------
# the bundled manifest is accepted by the real Scenario Compiler
# --------------------------------------------------------------------------


def test_bundled_manifest_compiles_a_scenario_and_is_recorded_in_the_plan() -> None:
    manifest = load_bundled_capability_manifest()
    plan = support.compiled_plan(duration_s=1.0)
    assert plan.engine_capability_api == manifest.engine_capability_api
    assert plan.expanded_scenario.scenario_id == "ns3-engine-line"
    assert plan.materialized_irs == ()
    assert len(plan.build_plan_digest) == 64


def test_bundled_manifest_compiles_a_scenario_that_uses_every_domain() -> None:
    """A jammer, a fault, a transmit-only stack and a control policy writing a declared knob."""
    manifest = load_bundled_capability_manifest()
    scenario = support.line_scenario(duration_s=2.0)
    terminal = scenario.node_profiles["terminal"]
    jammer = terminal.model_copy(
        update={
            "profile_id": "jammer",
            "role": NodeRole.JAMMER,
            "interfaces": (
                terminal.interfaces[0].model_copy(
                    update={"protocol_stack": support.model("mac.tx_only.v1")}
                ),
            ),
        }
    )
    policy = PluginManifest(
        plugin_id="policy.power_control",
        version="1.0.0",
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="power_control:Policy",
        dependencies_lock_hash="lock-power-control",
        config_schema={"type": "object", "additionalProperties": False},
        requires_observables=("sinr_db", "interference_dbm"),
        requires_knobs=(support.TX_POWER_KNOB,),
        writes_knobs=(support.TX_POWER_KNOB,),
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name="spectrum_control"),
    )
    scenario = scenario.model_copy(
        update={
            "node_profiles": {**scenario.node_profiles, "jammer": jammer},
            "nodes": {
                **scenario.nodes,
                "red": scenario.nodes["b"].model_copy(
                    update={"node_id": "red", "profile_id": "jammer"}
                ),
            },
            "jammers": {
                "red": JammerSpec(
                    jammer_id="red",
                    node_id="red",
                    interface_id=support.INTERFACE,
                    waveform=support.model("jam.wideband.v1", duty_cycle=0.5),
                )
            },
            "faults": {
                "b-offline": FaultSpec(
                    fault_id="b-offline",
                    target_scope=ControlScope(node_ids=("b",)),
                    rule=support.model("fault.permanent.v1"),
                )
            },
            "plugin_bindings": {
                "power": PluginBinding(
                    instance_id="power",
                    plugin_id="policy.power_control",
                    plugin_version="1.0.0",
                    scope=ControlScope(subnet_ids=("alpha",)),
                    trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
                )
            },
        }
    )
    plan = compile_scenario(scenario, manifest, plugins={("policy.power_control", "1.0.0"): policy})
    # The policy owns the knob on the interfaces of its scope, and runs in its declared stage.
    assert plan.scoped_knob_owners == {
        f"iface:a:{support.INTERFACE}::{support.TX_POWER_KNOB}": "power"
    }
    stages = [slot.stage_name for slot in plan.control_dag]
    slot = plan.control_dag[stages.index("spectrum_control")]
    assert slot.instance_ids == ("power",)
    assert "jammer:red" in plan.creation_order
    assert "fault:b-offline" in plan.creation_order


def test_bundled_manifest_provides_every_primitive_the_official_presets_name() -> None:
    manifest = load_bundled_capability_manifest()
    provided = {(primitive.primitive_id, primitive.version) for primitive in manifest.primitives}
    bundles = sorted(
        path for path in PRESETS_DIR.iterdir() if path.suffix in {".yaml", ".yml", ".json"}
    )
    assert bundles, "the official presets are part of what the bundled manifest must serve"
    for path in bundles:
        preset = load_preset_file(path)
        slots = []
        for profile in preset.node_profiles.values():
            slots.append(profile.mobility)
            slots += [interface.antenna for interface in profile.interfaces]
            slots += [interface.protocol_stack for interface in profile.interfaces]
        for slot in slots:
            assert (slot.type, slot.version) in provided, f"{path.name} needs {slot.type}"


# --------------------------------------------------------------------------
# the manifest of the engine that actually runs
# --------------------------------------------------------------------------


def test_engine_export_reproduces_the_bundled_manifest_byte_for_byte(
    compiled_engine: Path, tmp_path: Path
) -> None:
    """The golden fixture is no hand-written copy: it is what the engine's sources export."""
    exported = subprocess.run(
        [str(compiled_engine), "--export-manifest", "--cpu-arch", "linux/amd64"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert exported.stdout.encode("utf-8") == support.bundled_manifest_bytes()
    to_file = tmp_path / "manifest.json"
    subprocess.run(
        [
            str(compiled_engine),
            "--export-manifest",
            "--cpu-arch",
            "linux/amd64",
            "--out",
            str(to_file),
        ],
        check=True,
    )
    assert to_file.read_bytes() == support.bundled_manifest_bytes()


def test_engine_export_validates_and_reports_the_native_architecture(
    compiled_engine: Path,
) -> None:
    exported = subprocess.run(
        [str(compiled_engine), "--export-manifest"], capture_output=True, text=True, check=True
    )
    manifest = load_capability_manifest(json.loads(exported.stdout), source="wsim_engine")
    assert manifest.cpu_arch.value.startswith(("linux/", "darwin/"))
    assert manifest.primitives == load_bundled_capability_manifest().primitives


def test_engine_refuses_to_export_a_manifest_for_an_unknown_architecture(
    compiled_engine: Path,
) -> None:
    refused = subprocess.run(
        [str(compiled_engine), "--export-manifest", "--cpu-arch", "linux/riscv64"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 1
    error = json.loads(refused.stderr)["error"]
    assert error["code"] == "ENGINE_VALIDATION_ERROR"
    assert "linux/riscv64" in error["message"]


def test_engine_identifies_its_build(compiled_engine: Path) -> None:
    version = json.loads(
        subprocess.run(
            [str(compiled_engine), "--version"], capture_output=True, text=True, check=True
        ).stdout
    )
    assert version["engine"] == "wsim_engine"
    assert version["engine_capability_api"] == "1.0.0"
    assert version["ns3_baseline_id"] == "ns3-3.43-wsim-1"
    assert version["native_cpu_arch"] in {
        "darwin/x86_64",
        "darwin/arm64",
        "linux/amd64",
        "linux/arm64",
    }
    # The host build has neither optional backend; the Docker image is what adds them.
    assert version["ns3_linked"] is False
    assert version["parquet_ir"] is False
    assert version["runtime"] == "standalone-scaffold"


# --------------------------------------------------------------------------
# discovering the manifest of an engine
# --------------------------------------------------------------------------


def test_manifest_is_discovered_from_the_engine_itself(tmp_path: Path) -> None:
    program = support.make_stub(tmp_path)
    manifest, argv = export_capability_manifest(Ns3BackendConfig.binary(program, timeout_s=30.0))
    assert manifest == load_bundled_capability_manifest()
    assert argv == [str(program), "--export-manifest"]


def test_adapter_reads_the_manifest_once_and_keeps_it(tmp_path: Path) -> None:
    log = tmp_path / "argv.log"
    program = support.make_stub(tmp_path, {"record_argv_to": str(log)})
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(program, timeout_s=30.0))
    assert adapter.capability_manifest() == adapter.capability_manifest()
    assert adapter.capability_manifest() == load_bundled_capability_manifest()
    # The engine was started exactly once, to export its manifest.
    assert [record.argv for record in support.recorded(log)] == [
        [str(program), "--export-manifest"]
    ]


def test_a_manifest_file_replaces_discovery(tmp_path: Path) -> None:
    log = tmp_path / "argv.log"
    program = support.make_stub(tmp_path, {"record_argv_to": str(log)})
    manifest_file = tmp_path / "exported.json"
    manifest_file.write_bytes(support.bundled_manifest_bytes())
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(program, manifest_path=manifest_file))
    assert adapter.capability_manifest() == load_bundled_capability_manifest()
    assert support.recorded(log) == []  # the engine was never asked


def test_a_missing_manifest_file_is_a_resource_not_found(tmp_path: Path) -> None:
    absent = tmp_path / "absent.json"
    adapter = Ns3EngineAdapter(
        Ns3BackendConfig.binary(tmp_path / "wsim_engine", manifest_path=absent)
    )
    with pytest.raises(ResourceNotFoundError) as missing:
        adapter.capability_manifest()
    assert missing.value.http_status == 404
    assert missing.value.details["path"] == str(absent)


@pytest.mark.parametrize(
    ("content", "reported"),
    [
        ("{not json", "is not valid JSON"),
        (json.dumps(INVALID_DOCUMENTS["unknown cpu arch"]), "linux/riscv64"),
    ],
    ids=["not json", "invalid manifest"],
)
def test_an_unusable_manifest_file_is_a_schema_error(
    tmp_path: Path, content: str, reported: str
) -> None:
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(content, encoding="utf-8")
    adapter = Ns3EngineAdapter(
        Ns3BackendConfig.binary(tmp_path / "wsim_engine", manifest_path=manifest_file)
    )
    with pytest.raises(SchemaValidationError) as invalid:
        adapter.capability_manifest()
    assert invalid.value.http_status == 400
    assert reported in invalid.value.message


def test_output_that_is_not_a_manifest_is_a_schema_error(tmp_path: Path) -> None:
    program = support.make_stub(tmp_path, {"manifest_stdout": "garbage"})
    with pytest.raises(SchemaValidationError) as invalid:
        export_capability_manifest(Ns3BackendConfig.binary(program, timeout_s=30.0))
    assert "this is not a manifest" in invalid.value.details["stdout"]


def test_a_failing_manifest_export_is_an_engine_error_with_the_stderr(tmp_path: Path) -> None:
    program = support.make_stub(
        tmp_path, {"startup": {"exit_code": 3, "stderr": "cannot load libns3"}}
    )
    with pytest.raises(EngineExecutionError) as failed:
        export_capability_manifest(Ns3BackendConfig.binary(program, timeout_s=30.0))
    assert failed.value.http_status == 500
    assert failed.value.error_code == "ENGINE_EXECUTION_ERROR"
    assert failed.value.details["reason"] == "engine_exited"
    assert failed.value.details["command"] == "--export-manifest"
    assert failed.value.details["exit_code"] == 3
    assert "cannot load libns3" in failed.value.details["stderr"]
    assert failed.value.details["argv"][0] == str(program)


def test_a_missing_engine_program_is_an_engine_error(tmp_path: Path) -> None:
    program = tmp_path / "not-installed" / "wsim_engine"
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(program))
    with pytest.raises(EngineExecutionError) as missing:
        adapter.capability_manifest()
    assert missing.value.http_status == 500
    assert missing.value.details["reason"] == "engine_not_found"
    assert missing.value.details["argv"] == [str(program), "--export-manifest"]


def test_an_unfinished_manifest_export_is_timed_out(tmp_path: Path) -> None:
    program = support.make_stub(tmp_path, {"startup": {"sleep_s": 30.0}})
    with pytest.raises(EngineExecutionError) as slow:
        export_capability_manifest(
            Ns3BackendConfig.binary(program, timeout_s=0.5, terminate_grace_s=2.0)
        )
    assert slow.value.details["reason"] == "timeout"
    assert slow.value.details["timeout_s"] == 0.5
