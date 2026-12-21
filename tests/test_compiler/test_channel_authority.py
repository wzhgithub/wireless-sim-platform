"""Mutually exclusive ``ChannelAuthorityMode`` and the ``ΔPSD`` math guard (Seam S1)."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    InterferencePruningPolicy,
    LogicalLinkSpec,
    ResourceNotFoundError,
    ScenarioSpec,
    SchemaValidationError,
    SemanticValidationError,
)

from .support import (
    BACKHAUL_BAND,
    PASSTHROUGH,
    SYNTHETIC,
    assert_error,
    engine_manifest,
    link_replay_scenario,
    terminal_profile,
    trace_asset,
    trace_binding,
)

MEASURED_LOSS = ChannelAuthorityMode.MEASURED_LOSS_TRACE
MEASURED_SINR = ChannelAuthorityMode.MEASURED_SINR_TRACE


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
