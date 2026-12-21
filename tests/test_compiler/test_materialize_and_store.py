"""Materialized Plugin resolution and artifact-store integration (Seam S1)."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.compiler import build_plan_digest_payload, compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ConfidenceLevel,
    ControlScope,
    DataAssetKind,
    EngineCapabilityManifest,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    MaterializedIrKind,
    ModelSpecRef,
    PluginBinding,
    PluginKind,
    PluginManifest,
    PresetRef,
    ResourceNotFoundError,
    ScenarioPreset,
    ScenarioSpec,
    SchemaValidationError,
    SemanticValidationError,
    sha256_canonical,
)

from .support import (
    OBJECT_SCHEMA,
    PASSTHROUGH,
    POWER_PLUGIN_ID,
    SYNTHETIC,
    TX_POWER_KNOB,
    GridMaterializedPlugin,
    MaterializationCall,
    MemoryStore,
    RecordingMaterializer,
    assert_error,
    control_binding,
    control_manifest,
    engine_manifest,
    link,
    link_replay_scenario,
    materialized_manifest,
    physical_scenario,
    terminal_profile,
    trace_asset,
    trace_binding,
    with_bindings,
)

BEAM = ("ant.custom_beam", "1.0.0")
CALIBRATED = ("chan.calibrated", "1.0.0")
ASSET_KEY = ("field-link-01", "1.0.0")
BEAM_PARAMS = {"beamwidth_deg": 30.0}
BEAM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"beamwidth_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 180}},
    "required": ["beamwidth_deg"],
    "additionalProperties": False,
}
GRID = GridMaterializedPlugin()


def beam_manifest(
    kind: MaterializedIrKind = MaterializedIrKind.ANTENNA_GAIN_GRID,
) -> PluginManifest:
    return materialized_manifest(BEAM[0], kind=kind, config_schema=BEAM_SCHEMA)


def calibrated_manifest() -> PluginManifest:
    return materialized_manifest(
        CALIBRATED[0],
        kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        config_schema=OBJECT_SCHEMA,
    )


def materialized_binding(
    plugin: tuple[str, str] = BEAM,
    params: dict[str, Any] | None = None,
    instance_id: str | None = None,
) -> PluginBinding:
    return PluginBinding(
        instance_id=instance_id or f"materialize-{plugin[0]}",
        plugin_id=plugin[0],
        plugin_version=plugin[1],
        params=dict(params if params is not None else BEAM_PARAMS),
    )


def compile_materialized(
    spec: ScenarioSpec,
    *,
    materializer: RecordingMaterializer,
    capability: EngineCapabilityManifest | None = None,
    implementations: dict[tuple[str, str], GridMaterializedPlugin] | None = None,
    assets: dict[tuple[str, str], CollectedDataAsset] | None = None,
    **options: Any,
) -> BuildPlan:
    """Compile with both example Materialized Plugins registered and implemented."""
    manifests = (beam_manifest(), calibrated_manifest())
    return compile_scenario(
        spec,
        capability or engine_manifest(),
        plugins={(m.plugin_id, m.version): m for m in manifests},
        materialized_plugins=implementations
        if implementations is not None
        else {BEAM: GRID, CALIBRATED: GRID},
        materializer=materializer,
        assets=assets,
        **options,
    )


def with_beam_antenna(spec: ScenarioSpec, antenna: ModelSpecRef) -> ScenarioSpec:
    """Point every Radio Interface of the terminal profile at ``antenna``."""
    profiles = dict(spec.node_profiles)
    terminal = profiles["terminal"]
    interfaces = tuple(
        interface.model_copy(update={"antenna": antenna}) for interface in terminal.interfaces
    )
    profiles["terminal"] = terminal.model_copy(update={"interfaces": interfaces})
    return spec.model_copy(update={"node_profiles": profiles})


def bound(asset: CollectedDataAsset, *node_ids: str) -> Any:
    return trace_binding(asset, node_ids=node_ids, interface_ids=("rf0",))


# --------------------------------------------------------------------------
# Materialized Plugin resolution through the injected Materializer
# --------------------------------------------------------------------------


def test_materialized_plugin_binding_resolves_ir_through_the_injected_materializer() -> None:
    materializer = RecordingMaterializer()
    spec = with_bindings(physical_scenario(), materialized_binding())

    plan = compile_materialized(spec, materializer=materializer)

    [artifact] = plan.materialized_irs
    assert artifact.kind is MaterializedIrKind.ANTENNA_GAIN_GRID
    assert artifact.ir_schema_version == "1.0"
    assert ("ant.custom_beam", PluginKind.MATERIALIZED_MODEL) in [
        (locked.plugin_id, locked.kind) for locked in plan.resolved_plugins
    ]
    assert materializer.calls == [
        MaterializationCall(
            plugin_id="ant.custom_beam",
            plugin_version="1.0.0",
            params_sha256=sha256_canonical(BEAM_PARAMS),
            upstream_asset_ids=(),
            seed=42,
            hardware_profile_tag="cpu-generic",
            no_cache=False,
        )
    ]
    # A build-time plugin is never scheduled as a runtime control policy.
    scheduled = {instance for slot in plan.control_dag for instance in slot.instance_ids}
    assert "materialize-ant.custom_beam" not in scheduled


@pytest.mark.parametrize(
    ("hardware_profile_tag", "no_cache"),
    [("cuda-blackwell", True), ("cpu-generic", False)],
    ids=["gpu-no-cache", "cpu-default"],
)
def test_materializer_receives_the_scenario_seed_hardware_profile_and_cache_choice(
    hardware_profile_tag: str, no_cache: bool
) -> None:
    materializer = RecordingMaterializer()
    spec = physical_scenario().model_copy(update={"base_seed": 20261221})

    compile_materialized(
        with_bindings(spec, materialized_binding()),
        materializer=materializer,
        hardware_profile_tag=hardware_profile_tag,
        no_cache=no_cache,
    )

    call = materializer.calls[0]
    assert (call.seed, call.hardware_profile_tag, call.no_cache) == (
        20261221,
        hardware_profile_tag,
        no_cache,
    )


def test_identical_materializations_are_computed_once() -> None:
    materializer = RecordingMaterializer()
    spec = with_bindings(
        physical_scenario(),
        materialized_binding(instance_id="wide"),
        materialized_binding(instance_id="wide_again"),
        materialized_binding(params={"beamwidth_deg": 10.0}, instance_id="narrow"),
    )

    plan = compile_materialized(spec, materializer=materializer)

    assert len(materializer.calls) == 2
    assert [len(plan.materialized_irs), len(plan.resolved_plugins)] == [2, 1]


def test_model_slot_may_reference_a_materialized_plugin() -> None:
    materializer = RecordingMaterializer()
    slot = ModelSpecRef(type=BEAM[0], version=BEAM[1], params=dict(BEAM_PARAMS))

    plan = compile_materialized(
        with_beam_antenna(physical_scenario(), slot), materializer=materializer
    )

    # All 52 terminals share the profile: the same invocation is materialized exactly once.
    assert len(materializer.calls) == 1
    assert materializer.calls[0].params_sha256 == sha256_canonical(BEAM_PARAMS)
    assert len(plan.materialized_irs) == 1


def test_upstream_assets_are_the_bound_assets_an_invocation_names() -> None:
    loss = trace_asset("field-link-01")
    sweep = trace_asset("noise-sweep-02", kind=DataAssetKind.INTERFERENCE_PSD)
    binding = materialized_binding(CALIBRATED, {"calibration_asset": "field-link-01"})
    spec = with_bindings(physical_scenario(), binding).model_copy(
        update={"data_bindings": (bound(loss, "t00"), bound(sweep, "t01"))}
    )
    materializer = RecordingMaterializer()

    plan = compile_materialized(
        spec,
        materializer=materializer,
        assets={(loss.asset_id, loss.version): loss, (sweep.asset_id, sweep.version): sweep},
    )

    # Dependencies are declared, not guessed: the unrelated sweep is not an input.
    assert materializer.calls[0].upstream_asset_ids == ("field-link-01",)
    assert plan.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED


def test_invocation_naming_no_asset_is_a_pure_model_ir() -> None:
    loss = trace_asset()
    binding = materialized_binding(CALIBRATED, {"ray_bounces": 2})
    spec = with_bindings(physical_scenario(), binding).model_copy(
        update={"data_bindings": (bound(loss, "t00"),)}
    )

    plan = compile_materialized(
        spec, materializer=RecordingMaterializer(), assets={ASSET_KEY: loss}
    )

    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_measured_replay_mixed_with_a_model_only_ir_is_hybrid_calibrated() -> None:
    spec, assets = link_replay_scenario(
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE, propagation=PASSTHROUGH
    )

    plan = compile_materialized(
        with_bindings(spec, materialized_binding()),
        materializer=RecordingMaterializer(),
        assets=assets,
    )

    assert plan.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED


def test_ir_kind_the_engine_cannot_read_is_a_capability_mismatch() -> None:
    capability = engine_manifest().model_copy(
        update={"supported_ir_versions": {MaterializedIrKind.PER_LOOKUP_TABLE: "1.0"}}
    )

    with pytest.raises(CapabilityMismatchError) as exc_info:
        compile_materialized(
            with_bindings(physical_scenario(), materialized_binding()),
            materializer=RecordingMaterializer(),
            capability=capability,
        )

    assert "antenna_gain_grid" in assert_error(exc_info, "CAPABILITY_MISMATCH", 422).message


def test_model_slot_referencing_a_non_materialized_plugin_is_rejected() -> None:
    slot = ModelSpecRef(type=POWER_PLUGIN_ID, version="1.0.0")
    control = control_manifest(POWER_PLUGIN_ID, stage="spectrum_control")

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(
            with_beam_antenna(physical_scenario(), slot),
            engine_manifest(),
            plugins={(POWER_PLUGIN_ID, "1.0.0"): control},
        )

    assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)


def test_materialized_binding_params_are_validated_against_its_config_schema() -> None:
    with pytest.raises(SchemaValidationError) as exc_info:
        compile_materialized(
            with_bindings(
                physical_scenario(), materialized_binding(params={"beamwidth_deg": 400.0})
            ),
            materializer=RecordingMaterializer(),
        )

    assert "beamwidth_deg" in assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400).message


# --------------------------------------------------------------------------
# Missing collaborators fail fast with the right code
# --------------------------------------------------------------------------


def test_materialized_plugin_without_an_injected_materializer_is_rejected() -> None:
    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(
            with_bindings(physical_scenario(), materialized_binding()),
            engine_manifest(),
            plugins={BEAM: beam_manifest()},
            materialized_plugins={BEAM: GRID},
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "ant.custom_beam" in error.message
    assert "Materializer" in error.message


def test_missing_materialized_plugin_implementation_is_a_resource_not_found() -> None:
    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_materialized(
            with_bindings(physical_scenario(), materialized_binding()),
            materializer=RecordingMaterializer(),
            implementations={},
        )

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details == {"plugin_id": BEAM[0], "version": BEAM[1]}


def test_binding_referencing_an_unregistered_plugin_is_a_resource_not_found() -> None:
    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_scenario(
            with_bindings(physical_scenario(), control_binding("power_control", POWER_PLUGIN_ID)),
            engine_manifest(),
        )

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details == {"plugin_id": POWER_PLUGIN_ID, "version": "1.0.0"}


# --------------------------------------------------------------------------
# build_plan_digest is stable across cache hits and store locations
# --------------------------------------------------------------------------


def test_build_plan_digest_ignores_ir_uri_and_cache_hit() -> None:
    spec = with_bindings(physical_scenario(), materialized_binding())

    cold = compile_materialized(spec, materializer=RecordingMaterializer())
    warm = compile_materialized(
        spec, materializer=RecordingMaterializer(cache_hit=True, uri_scheme="file")
    )

    assert (cold.materialized_irs[0].cache_hit, warm.materialized_irs[0].cache_hit) == (False, True)
    assert cold.materialized_irs[0].uri != warm.materialized_irs[0].uri
    assert warm.build_plan_digest == cold.build_plan_digest


def test_build_plan_digest_changes_with_ir_content() -> None:
    spec = with_bindings(physical_scenario(), materialized_binding())

    first = compile_materialized(spec, materializer=RecordingMaterializer(salt="a"))
    second = compile_materialized(spec, materializer=RecordingMaterializer(salt="b"))

    assert first.materialized_irs[0].artifact_sha256 != second.materialized_irs[0].artifact_sha256
    assert first.scenario_canonical_digest == second.scenario_canonical_digest
    assert first.build_plan_digest != second.build_plan_digest


# --------------------------------------------------------------------------
# ArtifactStore: fetch when maps are omitted, persist exactly once on success
# --------------------------------------------------------------------------

NODE_A = HeterogeneousNodeSpec(node_id="a", profile_id="terminal")
NODE_B = HeterogeneousNodeSpec(node_id="b", profile_id="terminal")
PRESET = ScenarioPreset(
    preset_id="wsim.base", version="1.0.0", node_profiles={"terminal": terminal_profile()}
)
POWER = control_manifest(POWER_PLUGIN_ID, stage="spectrum_control", writes_knobs=(TX_POWER_KNOB,))
TRACE = trace_asset()


def store_backed_case() -> tuple[ScenarioSpec, MemoryStore, dict[str, Any]]:
    spec = ScenarioSpec(
        scenario_id="store-backed",
        duration_s=5.0,
        preset_refs=(PresetRef(preset_id=PRESET.preset_id, version=PRESET.version),),
        environment=EnvironmentSpec(propagation=SYNTHETIC),
        nodes={"a": NODE_A, "b": NODE_B},
        logical_links={"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)},
        plugin_bindings={
            "power_control": control_binding(
                "power_control", POWER_PLUGIN_ID, scope=ControlScope(node_ids=("b",))
            )
        },
        data_bindings=(trace_binding(TRACE, node_ids=("a", "b"), interface_ids=("rf0",)),),
    )
    store = MemoryStore(
        presets={(PRESET.preset_id, PRESET.version): PRESET},
        plugins={(POWER_PLUGIN_ID, "1.0.0"): POWER},
        assets={ASSET_KEY: TRACE},
    )
    maps: dict[str, Any] = {
        "presets": {(PRESET.preset_id, PRESET.version): PRESET},
        "plugins": {(POWER_PLUGIN_ID, "1.0.0"): POWER},
        "assets": {ASSET_KEY: TRACE},
    }
    return spec, store, maps


def test_store_supplies_presets_plugins_and_assets_and_persists_the_plan_once() -> None:
    spec, store, maps = store_backed_case()
    expected = compile_scenario(spec, engine_manifest(), **maps)

    plan = compile_scenario(spec, engine_manifest(), store=store)

    assert plan == expected
    assert store.saved_build_plans == [plan]
    assert store.calls.count("save_build_plan") == 1
    # Store-fetched assets are the authoritative copies: their content digest is re-verified.
    assert store.verified_assets == [(TRACE.uri, TRACE.sha256)]


def test_explicit_mappings_take_precedence_over_the_store() -> None:
    spec, store, maps = store_backed_case()
    other = TRACE.model_copy(update={"sha256": "f" * 64})

    plan = compile_scenario(spec, engine_manifest(), store=store, assets={ASSET_KEY: other})

    assert plan.resolved_assets == (other,)
    assert "get_asset" not in store.calls
    assert "verify_file_sha256" not in store.calls


def test_failed_compile_persists_nothing() -> None:
    spec, store, _ = store_backed_case()
    store.plugins.clear()

    with pytest.raises(ResourceNotFoundError):
        compile_scenario(spec, engine_manifest(), store=store)

    assert store.saved_build_plans == []
    assert "save_build_plan" not in store.calls


def test_persisted_plan_carries_its_final_digest() -> None:
    spec, store, _ = store_backed_case()

    plan = compile_scenario(spec, engine_manifest(), store=store)

    [saved] = store.saved_build_plans
    assert saved.build_plan_digest == sha256_canonical(build_plan_digest_payload(saved))
    assert plan.build_plan_digest == saved.build_plan_digest


def test_store_asset_failing_content_verification_is_an_integrity_error() -> None:
    spec, store, _ = store_backed_case()
    store.corrupt_assets.add(TRACE.uri)

    with pytest.raises(ArtifactIntegrityError) as exc_info:
        compile_scenario(spec, engine_manifest(), store=store)

    assert_error(exc_info, "ARTIFACT_INTEGRITY_ERROR", 409)
    assert store.saved_build_plans == []


# --------------------------------------------------------------------------
# Persistence is idempotent: a plan is identified by its digest
# --------------------------------------------------------------------------


def test_recompiling_the_same_scenario_through_a_store_persists_the_plan_once() -> None:
    spec, store, _ = store_backed_case()

    first = compile_scenario(spec, engine_manifest(), store=store)
    second = compile_scenario(spec, engine_manifest(), store=store)

    assert second == first
    assert store.calls.count("save_build_plan") == 1
    assert store.saved_build_plans == [first]


def test_a_store_that_rejects_duplicate_plans_is_never_asked_to_save_one_twice() -> None:
    spec, store, _ = store_backed_case()
    store.rejects_duplicate_plans = True

    compile_scenario(spec, engine_manifest(), store=store)
    compile_scenario(spec, engine_manifest(), store=store)

    assert store.calls.count("save_build_plan") == 1


def test_a_different_plan_is_always_persisted() -> None:
    spec, store, _ = store_backed_case()
    compile_scenario(spec, engine_manifest(), store=store)

    other = compile_scenario(
        spec.model_copy(update={"duration_s": 20.0}), engine_manifest(), store=store
    )

    assert store.saved_build_plans[-1] == other
    assert store.calls.count("save_build_plan") == 2


def test_a_store_reporting_a_missing_plan_as_none_still_receives_the_plan() -> None:
    spec, store, _ = store_backed_case()
    store.missing_plan_is_none = True

    plan = compile_scenario(spec, engine_manifest(), store=store)

    assert store.saved_build_plans == [plan]
