"""Mutually exclusive ``ChannelAuthorityMode`` and the ``ΔPSD`` math guard (Seam S1)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from plugins_examples.geometry_propagation import PLUGIN_ID as GEOMETRY
from plugins_examples.geometry_propagation import geometry_propagation_manifest
from plugins_examples.sionna_rt_adapter import PLUGIN_ID as SIONNA_RT
from plugins_examples.sionna_rt_adapter import sionna_rt_manifest
from wsim.compiler import compile_scenario
from wsim.compiler.semantics import CHANNEL_TRACER_PLUGIN_IDS
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ConfidenceLevel,
    EngineCapabilityManifest,
    InterferencePruningPolicy,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    PluginBinding,
    PluginManifest,
    PrimitiveCategory,
    PrimitiveSchema,
    ResourceNotFoundError,
    ScenarioSpec,
    SchemaValidationError,
    SemanticValidationError,
)

from .support import (
    BACKHAUL_BAND,
    PASSTHROUGH,
    SYNTHETIC,
    GridMaterializedPlugin,
    RecordingMaterializer,
    assert_error,
    engine_manifest,
    link_replay_scenario,
    materialized_manifest,
    terminal_profile,
    trace_asset,
    trace_binding,
)

MEASURED_LOSS = ChannelAuthorityMode.MEASURED_LOSS_TRACE
MEASURED_SINR = ChannelAuthorityMode.MEASURED_SINR_TRACE
#: The test engine every scenario here compiles against unless it says otherwise.
TEST_ENGINE = engine_manifest()
#: The two tracers the platform ships: the built-in ray caster and the Sionna RT adapter.
GEOMETRY_MANIFEST = geometry_propagation_manifest()
TRACERS = [GEOMETRY_MANIFEST, sionna_rt_manifest()]


def compile_replay(*, mode: ChannelAuthorityMode, propagation: Any, **scenario: Any) -> BuildPlan:
    """Compile the measured link ``a → b`` scenario with the given channel-authority settings."""
    spec, assets = link_replay_scenario(mode=mode, propagation=propagation, **scenario)
    return compile_scenario(spec, engine_manifest(), assets=assets)


def with_pruning(spec: ScenarioSpec, policy: InterferencePruningPolicy) -> ScenarioSpec:
    return spec.model_copy(update={"interference_pruning": policy})


# --------------------------------------------------------------------------
# MEASURED_LOSS_TRACE: the trace is the only loss authority on the link
# --------------------------------------------------------------------------


def test_measured_loss_trace_paired_with_synthetic_propagation_is_rejected() -> None:
    # log-distance + measured loss would attenuate every wanted link twice.
    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_replay(mode=MEASURED_LOSS, propagation=SYNTHETIC)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert "MEASURED_LOSS_TRACE" in error.message
    assert error.details["propagation_model"] == "prop.log_distance.v1"


def test_measured_loss_trace_with_passthrough_propagation_compiles() -> None:
    plan = compile_replay(mode=MEASURED_LOSS, propagation=PASSTHROUGH)

    assert [asset.asset_id for asset in plan.resolved_assets] == ["field-link-01"]
    assert plan.expanded_scenario.environment.propagation == PASSTHROUGH


# --------------------------------------------------------------------------
# MEASURED_SINR_TRACE: ΔPSD needs S(t) and a noise-plus-interference floor
# --------------------------------------------------------------------------


def test_scalar_sinr_trace_under_a_co_channel_jammer_is_rejected() -> None:
    # 1/SINR_new = 1/SINR_old + ΔI/S cannot be evaluated from a scalar SINR trace.
    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_replay(mode=MEASURED_SINR, propagation=SYNTHETIC, with_jammer=True)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert error.details["channel_mode"] == "measured_sinr_trace"
    assert any("red-wideband" in source for source in error.details["co_channel_sources"])


def test_scalar_sinr_trace_under_a_co_channel_interferer_link_is_rejected() -> None:
    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_replay(mode=MEASURED_SINR, propagation=SYNTHETIC, with_interferer=True)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert any("'cd'" in source for source in error.details["co_channel_sources"])


@pytest.mark.parametrize(
    "asset_flags",
    [
        {"reference_power": True, "noise_plus_interference": True},
        {"reference_power": True, "full_psd": True},
        {"reference_power": True, "noise_plus_interference": True, "full_psd": True},
    ],
    ids=["reference-plus-noise", "reference-plus-psd", "reference-plus-both"],
)
def test_sinr_trace_with_reference_power_and_a_noise_floor_tolerates_jamming(
    asset_flags: dict[str, bool],
) -> None:
    plan = compile_replay(
        mode=MEASURED_SINR,
        propagation=SYNTHETIC,
        with_jammer=True,
        with_interferer=True,
        **asset_flags,
    )

    assert plan.resolved_assets[0].has_reference_signal_power_s is True


@pytest.mark.parametrize(
    ("asset_flags", "missing"),
    [
        ({"full_psd": True}, "has_reference_signal_power_s"),
        ({"noise_plus_interference": True}, "has_reference_signal_power_s"),
        ({"reference_power": True}, "has_noise_plus_interference or has_full_psd"),
        (
            {"reference_power": True, "noise_plus_interference": False},
            "has_noise_plus_interference or has_full_psd",
        ),
    ],
    ids=["psd-without-reference", "noise-without-reference", "reference-only", "explicit-false"],
)
def test_sinr_trace_lacking_the_delta_psd_inputs_is_rejected_under_jamming(
    asset_flags: dict[str, bool], missing: str
) -> None:
    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_replay(mode=MEASURED_SINR, propagation=SYNTHETIC, with_jammer=True, **asset_flags)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert missing in error.message


def test_isolated_scalar_sinr_link_replays_without_injected_interference() -> None:
    # The wanted transmitter a is never counted as an interferer of its own receiver b.
    plan = compile_replay(mode=MEASURED_SINR, propagation=SYNTHETIC)

    assert (
        plan.expanded_scenario.node_profiles["measured"].interfaces[0].channel_mode is MEASURED_SINR
    )


def test_band_disjoint_interferer_is_not_a_co_channel_source() -> None:
    # The interferer transmits on the 5.8 GHz backhaul band; the measured link is at 2.4 GHz.
    compile_replay(
        mode=MEASURED_SINR,
        propagation=SYNTHETIC,
        with_interferer=True,
        interferer_band=BACKHAUL_BAND,
    )


def test_disabling_band_overlap_pruning_makes_every_transmission_co_channel() -> None:
    spec, assets = link_replay_scenario(
        mode=MEASURED_SINR,
        propagation=SYNTHETIC,
        with_interferer=True,
        interferer_band=BACKHAUL_BAND,
    )
    spec = with_pruning(spec, InterferencePruningPolicy(require_band_overlap=False))

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_scenario(spec, engine_manifest(), assets=assets)

    assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)


def test_wanted_signal_from_a_partner_that_also_transmits_elsewhere_is_co_channel() -> None:
    # c → b is wanted when b receives from c, but c → d makes c a potential interferer at b.
    spec, assets = link_replay_scenario(
        mode=MEASURED_SINR, propagation=SYNTHETIC, with_interferer=True
    )
    links = dict(spec.logical_links)
    links["cb"] = LogicalLinkSpec(
        link_id="cb",
        src_node_id="c",
        src_interface_id="rf0",
        dst_node_id="b",
        dst_interface_id="rf0",
    )

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_scenario(
            spec.model_copy(update={"logical_links": links}), engine_manifest(), assets=assets
        )

    assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)


# --------------------------------------------------------------------------
# A measured channel authority must be backed by a bound trace asset
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [MEASURED_LOSS, MEASURED_SINR], ids=["loss", "sinr"])
def test_measured_channel_mode_without_a_bound_trace_asset_is_rejected(
    mode: ChannelAuthorityMode,
) -> None:
    spec, _ = link_replay_scenario(mode=mode, propagation=PASSTHROUGH)
    spec = spec.model_copy(update={"data_bindings": ()})

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_scenario(spec, engine_manifest())

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert "b/rf0" in error.message


def test_trace_asset_that_does_not_cover_the_interface_does_not_back_it() -> None:
    asset = trace_asset()
    binding = trace_binding(asset, node_ids=("a", "b"), interface_ids=("rf7",))
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    spec = spec.model_copy(update={"data_bindings": (binding,)})

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_scenario(spec, engine_manifest(), assets=assets)

    assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)


def test_binding_reference_to_an_unresolved_asset_is_a_resource_not_found() -> None:
    spec, _ = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)

    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_scenario(spec, engine_manifest())

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert error.details == {"asset_id": "field-link-01", "version": "1.0.0"}


def test_asset_with_a_malformed_sha256_is_rejected() -> None:
    asset = trace_asset().model_copy(update={"sha256": "z" * 64})
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    assets = {(asset.asset_id, asset.version): asset}

    with pytest.raises(SchemaValidationError) as exc_info:
        compile_scenario(spec, engine_manifest(), assets=assets)

    assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)


def test_one_asset_bound_at_two_versions_is_rejected() -> None:
    old = trace_asset(version="0.9.0")
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    assets = {(old.asset_id, old.version): old, **assets}
    bindings = (
        *spec.data_bindings,
        trace_binding(old, node_ids=("a", "b"), interface_ids=("rf0",)),
    )

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_scenario(
            spec.model_copy(update={"data_bindings": bindings}), engine_manifest(), assets=assets
        )

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "field-link-01" in error.message


def test_exact_duplicate_data_bindings_resolve_to_one_asset() -> None:
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    bindings = (*spec.data_bindings, *spec.data_bindings)

    plan = compile_scenario(
        spec.model_copy(update={"data_bindings": bindings}), engine_manifest(), assets=assets
    )

    assert len(plan.resolved_assets) == 1
    assert len(plan.expanded_scenario.data_bindings) == 1


def test_declared_but_unmounted_measured_profile_does_not_restrict_the_environment() -> None:
    # Only instantiated Radio Interfaces create a physical channel-authority combination.
    spec, assets = link_replay_scenario(mode=MEASURED_SINR, propagation=SYNTHETIC)
    profiles = dict(spec.node_profiles)
    profiles["unused-measured"] = terminal_profile(channel_mode=MEASURED_LOSS).model_copy(
        update={"profile_id": "unused-measured"}
    )
    profiles["physical"] = terminal_profile().model_copy(update={"profile_id": "physical"})
    spec = spec.model_copy(
        update={
            "node_profiles": profiles,
            "nodes": {
                key: node.model_copy(update={"profile_id": "physical"})
                for key, node in spec.nodes.items()
            },
        }
    )

    plan = compile_scenario(spec, engine_manifest(), assets=assets)

    assert set(plan.expanded_scenario.node_profiles) == {"measured", "physical", "unused-measured"}


# --------------------------------------------------------------------------
# A traced Radio Interface may be covered by a bound channel tracer
# --------------------------------------------------------------------------


def tracer_binding(
    manifest: PluginManifest, *into: tuple[str, str], instance_id: str = "tracer"
) -> PluginBinding:
    """A binding of the channel tracer ``manifest`` that traces a link from ``a`` to each
    ``(node, interface)`` of ``into``, as the two tracers the platform ships take their links.

    Both ends of every link stand where their nodes stand: ``a`` and ``b`` are both placed at
    ``WHERE_A_STANDS`` by ``link_replay_scenario``."""
    return PluginBinding(
        instance_id=instance_id,
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        params={
            "frequency_hz": 2.4e9,
            "sample_times_s": [0.0],
            "links": [
                traced_link("a", node_id, target_interface=interface_id)
                for node_id, interface_id in into
            ],
        },
    )


#: Where ``link_replay_scenario`` places both of its nodes.
WHERE_A_STANDS = (0.0, 0.0, 1.5)
#: The route of a node that walks, as a scenario names it for a Node Profile and, as a copy,
#: for the moving end of a traced link.
WALK: dict[str, Any] = {
    "type": "mob.waypoints.v1",
    "version": "1.0.0",
    "params": {
        "waypoints_m": [[0.0, 0.0, 0.0], [80.0, 0.0, 0.0]],
        "speed_mps": 1.6,
        "closed_loop": False,
    },
}


def traced_link(
    source: str,
    target: str,
    *,
    target_interface: str = "rf0",
    source_at: tuple[float, float, float] = WHERE_A_STANDS,
    target_at: tuple[float, float, float] = WHERE_A_STANDS,
    source_mobility: dict[str, Any] | None = None,
    target_mobility: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One link as the tracers take it: ``source`` to ``target``, each end placed where the link
    says and following the mobility the link names, if any."""
    link: dict[str, Any] = {
        "src_node_id": source,
        "src_interface_id": "rf0",
        "dst_node_id": target,
        "dst_interface_id": target_interface,
        "src_position_m": list(source_at),
        "dst_position_m": list(target_at),
    }
    if source_mobility is not None:
        link["src_mobility"] = source_mobility
    if target_mobility is not None:
        link["dst_mobility"] = target_mobility
    return link


def tracer_of(manifest: PluginManifest, *links: dict[str, Any]) -> PluginBinding:
    """A binding of the channel tracer ``manifest`` that traces exactly ``links``."""
    return PluginBinding(
        instance_id="tracer",
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        params={"frequency_hz": 2.4e9, "sample_times_s": [0.0], "links": list(links)},
    )


def with_a_walking(spec: ScenarioSpec, mobility: dict[str, Any]) -> ScenarioSpec:
    """The scenario with ``a`` mounted on a profile of its own whose mobility is ``mobility``."""
    profiles = dict(spec.node_profiles)
    profiles["walker"] = terminal_profile(channel_mode=MEASURED_LOSS).model_copy(
        update={"profile_id": "walker", "mobility": ModelSpecRef.model_validate(mobility)}
    )
    nodes = dict(spec.nodes)
    nodes["a"] = nodes["a"].model_copy(update={"profile_id": "walker"})
    return spec.model_copy(update={"node_profiles": profiles, "nodes": nodes})


#: The test engine, declaring the two mobilities a node is moved by besides standing still.
WALKING_ENGINE = engine_manifest(
    extra_primitives=[
        PrimitiveSchema(
            primitive_id=name,
            category=PrimitiveCategory.MOBILITY,
            version="1.0.0",
            params_json_schema={"type": "object"},
        )
        for name in ("mob.waypoints.v1", "mob.linear.v1")
    ]
)


def compile_traced(
    spec: ScenarioSpec,
    *bindings: PluginBinding,
    assets: Sequence[CollectedDataAsset] = (),
    capability: EngineCapabilityManifest = TEST_ENGINE,
) -> BuildPlan:
    """Compile a scenario that binds channel tracers, with every tracer's implementation."""
    manifests = {manifest.plugin_id: manifest for manifest in TRACERS}
    used = [manifests[binding.plugin_id] for binding in bindings]
    return compile_scenario(
        spec,
        capability,
        assets={(asset.asset_id, asset.version): asset for asset in assets},
        plugins={(manifest.plugin_id, manifest.version): manifest for manifest in used},
        materializer=RecordingMaterializer(),
        materialized_plugins={
            (manifest.plugin_id, manifest.version): GridMaterializedPlugin() for manifest in used
        },
    )


def traced_spec(
    binding: PluginBinding,
    mode: ChannelAuthorityMode = MEASURED_LOSS,
    propagation: Any = PASSTHROUGH,
    *,
    measured: bool = False,
) -> tuple[ScenarioSpec, dict[tuple[str, str], CollectedDataAsset]]:
    """The measured link ``a → b`` under ``binding``, with the asset the builder binds removed
    unless ``measured`` keeps it; the assets are returned beside the scenario either way."""
    spec, assets = link_replay_scenario(mode=mode, propagation=propagation)
    return spec.model_copy(
        update={
            "data_bindings": spec.data_bindings if measured else (),
            "plugin_bindings": {binding.instance_id: binding},
        }
    ), assets


@pytest.mark.parametrize("tracer", TRACERS, ids=lambda manifest: manifest.plugin_id)
def test_an_interface_a_bound_tracer_traces_a_link_to_is_covered_without_a_measured_asset(
    tracer: PluginManifest,
) -> None:
    """A trace a channel tracer computes is not a measurement (the record's Q23): binding the
    tracer to trace a link into a ``MEASURED_LOSS_TRACE`` interface is what covers it, and nothing
    measured stands behind the run."""
    binding = tracer_binding(tracer, ("a", "rf0"), ("b", "rf0"))
    spec, _ = traced_spec(binding)

    plan = compile_traced(spec, binding)

    assert plan.resolved_assets == ()
    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_a_tracer_that_traces_no_link_into_an_interface_does_not_cover_it() -> None:
    binding = tracer_binding(GEOMETRY_MANIFEST, ("b", "rf0"))  # a link into b alone
    spec, _ = traced_spec(binding)

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_traced(spec, binding)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert "a/rf0" in error.message and "b/rf0" not in error.message
    assert error.details["interfaces"] == ["a/rf0"]
    assert "channel tracer" in error.message


def test_a_traced_link_with_no_interface_named_covers_every_interface_of_its_node() -> None:
    """As the engine reads a trace, an empty interface id is a wildcard for that end's
    interfaces."""
    binding = tracer_binding(GEOMETRY_MANIFEST, ("a", ""), ("b", ""))
    spec, _ = traced_spec(binding)

    plan = compile_traced(spec, binding)

    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_an_interface_under_a_tracer_still_takes_its_loss_from_the_trace_alone() -> None:
    """The trace a tracer computes is the only loss authority on the link, as a measured one is:
    a synthetic propagation model beside it would attenuate the link twice."""
    binding = tracer_binding(GEOMETRY_MANIFEST, ("a", "rf0"), ("b", "rf0"))
    spec, _ = traced_spec(binding, propagation=SYNTHETIC)

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_traced(spec, binding)

    error = assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)
    assert error.details["propagation_model"] == "prop.log_distance.v1"


def test_a_tracer_does_not_cover_an_interface_under_a_measured_sinr_trace() -> None:
    """The tracer writes a path loss; a ``MEASURED_SINR_TRACE`` interface needs a SINR, which
    only a measured asset can stand behind."""
    binding = tracer_binding(GEOMETRY_MANIFEST, ("a", "rf0"), ("b", "rf0"))
    spec, _ = traced_spec(binding, mode=MEASURED_SINR)

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_traced(spec, binding)

    assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)


def test_an_interface_a_measurement_and_a_tracer_both_cover_is_graded_on_the_measurement() -> None:
    binding = tracer_binding(GEOMETRY_MANIFEST, ("a", "rf0"), ("b", "rf0"))
    spec, assets = traced_spec(binding, measured=True)

    plan = compile_traced(spec, binding, assets=tuple(assets.values()))

    assert plan.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED


def test_a_binding_of_a_plugin_that_is_no_channel_tracer_covers_nothing() -> None:
    """Only the two tracers the platform ships compute a channel trace; a binding of any other
    plugin, with the same parameters, leaves a measured interface unbacked."""
    other = materialized_manifest(
        "ant.some_other_plugin",
        kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        config_schema={"type": "object"},
    )
    binding = tracer_binding(other, ("a", "rf0"), ("b", "rf0"))
    spec, _ = traced_spec(binding)

    with pytest.raises(ChannelAuthorityConflictError) as exc_info:
        compile_scenario(
            spec,
            engine_manifest(),
            plugins={(other.plugin_id, other.version): other},
            materializer=RecordingMaterializer(),
            materialized_plugins={(other.plugin_id, other.version): GridMaterializedPlugin()},
        )

    assert_error(exc_info, "CHANNEL_AUTHORITY_CONFLICT", 422)


def test_the_tracers_the_compiler_knows_are_the_two_the_platform_ships() -> None:
    assert CHANNEL_TRACER_PLUGIN_IDS == (GEOMETRY, SIONNA_RT)


# --------------------------------------------------------------------------
# A traced link is cast from where its ends stand: each end must be its node
# --------------------------------------------------------------------------


def links_between(mobility_of_a: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The two directed links between ``a`` and ``b``, so that each of the two covers the other,
    with ``a``'s ends following ``mobility_of_a`` when it is given."""
    return [
        traced_link("a", "b", source_mobility=mobility_of_a),
        traced_link("b", "a", target_mobility=mobility_of_a),
    ]


@pytest.mark.parametrize("tracer", TRACERS, ids=lambda manifest: manifest.plugin_id)
def test_a_traced_link_whose_end_is_not_where_its_node_stands_is_refused(
    tracer: PluginManifest,
) -> None:
    """The link carries its own copy of each end's place, and the trace follows that copy. A node
    moved in the scenario without its link — as an editor that passes the binding through
    untouched leaves it — would run on a loss cast from where the node no longer stands."""
    moved = traced_link("a", "b", target_at=(100.0, 0.0, 1.5))
    binding = tracer_of(tracer, moved, traced_link("b", "a"))
    spec, _ = traced_spec(binding)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_traced(spec, binding)

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert "b" in error.message
    assert error.details["node_id"] == "b"
    assert error.details["link_position_m"] == [100.0, 0.0, 1.5]
    assert error.details["node_position_m"] == [0.0, 0.0, 1.5]


def test_a_traced_link_whose_end_walks_another_route_than_its_profile_is_refused() -> None:
    """The link's mobility is a copy of its Node Profile's: a route or a speed changed for the
    node alone would leave the trace following the old one."""
    faster = {**WALK, "params": {**WALK["params"], "speed_mps": 2.0}}
    binding = tracer_of(GEOMETRY_MANIFEST, *links_between(faster))
    spec, _ = traced_spec(binding)
    spec = with_a_walking(spec, WALK)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_traced(spec, binding, capability=WALKING_ENGINE)

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["profile_id"] == "walker"
    assert error.details["link_mobility"] == faster
    assert error.details["profile_mobility"] == WALK


def test_a_traced_link_to_a_node_that_walks_names_its_profile_s_route() -> None:
    """A node that walks is traced where it stands at each sample time only while the link names
    the route its Node Profile gives it; without it the trace is cast from the start of the walk
    for the whole run."""
    binding = tracer_of(GEOMETRY_MANIFEST, *links_between())
    spec, _ = traced_spec(binding)
    spec = with_a_walking(spec, WALK)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_traced(spec, binding, capability=WALKING_ENGINE)

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["profile_id"] == "walker"
    assert error.details["link_mobility"] is None
    assert error.details["profile_mobility"] == WALK


def test_a_traced_link_to_a_node_moved_as_its_profile_moves_it_compiles() -> None:
    """The copy that agrees with the node is what the trace is cast along: the compile keeps the
    route the link names, and the run is graded as a model's."""
    binding = tracer_of(GEOMETRY_MANIFEST, *links_between(WALK))
    spec, _ = traced_spec(binding)
    spec = with_a_walking(spec, WALK)

    plan = compile_traced(spec, binding, capability=WALKING_ENGINE)

    first, second = plan.expanded_scenario.plugin_bindings["tracer"].params["links"]
    assert first["src_mobility"] == second["dst_mobility"] == WALK
    assert plan.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_a_traced_link_to_a_node_moved_by_anything_but_a_route_is_refused() -> None:
    """The tracers follow a route and a speed and nothing else: a node moved at a constant
    velocity leaves every sample of a trace cast from where it started."""
    drifting = {
        "type": "mob.linear.v1",
        "version": "1.0.0",
        "params": {"velocity_mps": [1.0, 0.0, 0.0]},
    }
    binding = tracer_of(GEOMETRY_MANIFEST, *links_between())
    spec, _ = traced_spec(binding)
    spec = with_a_walking(spec, drifting)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_traced(spec, binding, capability=WALKING_ENGINE)

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["profile_mobility"] == drifting


def test_a_traced_link_that_names_a_node_the_scenario_does_not_have_is_refused() -> None:
    binding = tracer_of(GEOMETRY_MANIFEST, traced_link("a", "nowhere"), traced_link("b", "a"))
    spec, _ = traced_spec(binding)

    with pytest.raises(SemanticValidationError) as exc_info:
        compile_traced(spec, binding)

    error = assert_error(exc_info, "SEMANTIC_VALIDATION_ERROR", 422)
    assert error.details["node_id"] == "nowhere"
