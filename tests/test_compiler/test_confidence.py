"""Minimum ``confidence_level`` across all inputs (Seam S1): the weakest link sets the grade."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ConfidenceLevel,
    EnvironmentSpec,
    GapPolicy,
    HeterogeneousNodeSpec,
    LinkRole,
    ModelSpecRef,
    OutOfRangePolicy,
    ScenarioSpec,
)

from .support import (
    PASSTHROUGH,
    SYNTHETIC,
    engine_manifest,
    link,
    link_replay_scenario,
    physical_scenario,
    terminal_profile,
    trace_asset,
    trace_binding,
)

MEASURED_LOSS = ChannelAuthorityMode.MEASURED_LOSS_TRACE
MEASURED_SINR = ChannelAuthorityMode.MEASURED_SINR_TRACE
ASSET_KEY = ("field-link-01", "1.0.0")

MEASURED_REPLAY = ConfidenceLevel.MEASURED_REPLAY
HYBRID_CALIBRATED = ConfidenceLevel.HYBRID_CALIBRATED
MODEL_ASSUMPTION = ConfidenceLevel.MODEL_ASSUMPTION
EXTRAPOLATED = ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK


def compile_replay(
    mode: ChannelAuthorityMode, propagation: ModelSpecRef, **scenario: Any
) -> BuildPlan:
    spec, assets = link_replay_scenario(mode=mode, propagation=propagation, **scenario)
    return compile_scenario(spec, engine_manifest(), assets=assets)


def realign(
    spec: ScenarioSpec,
    assets: dict[tuple[str, str], CollectedDataAsset],
    **policy: Any,
) -> ScenarioSpec:
    """Rebind the trace asset to the measured link with a different data-alignment policy."""
    binding = trace_binding(
        assets[ASSET_KEY], node_ids=("a", "b"), interface_ids=("rf0",), **policy
    )
    return spec.model_copy(update={"data_bindings": (binding,)})


# --------------------------------------------------------------------------
# The four grades
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [MEASURED_LOSS, MEASURED_SINR], ids=["loss-trace", "sinr-trace"])
def test_measured_replay_when_every_link_replays_a_verified_trace_fail_fast(
    mode: ChannelAuthorityMode,
) -> None:
    # MEASURED_LOSS_TRACE needs a passthrough propagation model; SINR replay does not.
    propagation = PASSTHROUGH if mode is MEASURED_LOSS else SYNTHETIC

    plan = compile_replay(mode, propagation)

    assert plan.confidence_level is MEASURED_REPLAY
    assert plan.resolved_assets[0].asset_id == "field-link-01"


def test_hybrid_calibrated_when_measured_traces_are_mixed_with_a_physical_model() -> None:
    spec, assets = link_replay_scenario(
        mode=MEASURED_SINR,
        propagation=SYNTHETIC,
        with_interferer=True,
        reference_power=True,
        noise_plus_interference=True,
    )

    plan = compile_scenario(spec, engine_manifest(), assets=assets)

    # b adjudicates from a measured trace; d adjudicates through the physical propagation model.
    assert plan.confidence_level is HYBRID_CALIBRATED


def test_model_assumption_for_a_purely_physical_scenario() -> None:
    spec, _ = link_replay_scenario(mode=MEASURED_LOSS, propagation=SYNTHETIC)
    physical = spec.model_copy(
        update={
            "node_profiles": {
                "physical": terminal_profile().model_copy(update={"profile_id": "physical"})
            },
            "nodes": {
                key: HeterogeneousNodeSpec(node_id=key, profile_id="physical") for key in ("a", "b")
            },
            "data_bindings": (),
        }
    )

    plan = compile_scenario(physical, engine_manifest())

    assert plan.confidence_level is MODEL_ASSUMPTION


# --------------------------------------------------------------------------
# Explicit fallback policies always downgrade
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "policy",
    [GapPolicy.HOLD_LAST, GapPolicy.FALLBACK_MODEL],
    ids=["hold_last", "fallback_model"],
)
def test_gap_fallback_policies_downgrade_to_extrapolated(policy: GapPolicy) -> None:
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    spec = realign(spec, assets, gap_policy=policy)

    plan = compile_scenario(spec, engine_manifest(), assets=assets)

    assert plan.confidence_level is EXTRAPOLATED


def test_clamp_unscaled_downgrades_to_extrapolated() -> None:
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    spec = realign(spec, assets, out_of_range_policy=OutOfRangePolicy.CLAMP_UNSCALED)

    plan = compile_scenario(spec, engine_manifest(), assets=assets)

    assert plan.confidence_level is EXTRAPOLATED


def test_mark_unavailable_is_not_a_fallback_and_keeps_measured_replay() -> None:
    # Marking a gap unavailable fabricates nothing: the run fails honestly instead.
    spec, assets = link_replay_scenario(mode=MEASURED_LOSS, propagation=PASSTHROUGH)
    spec = realign(spec, assets, gap_policy=GapPolicy.MARK_UNAVAILABLE)

    plan = compile_scenario(spec, engine_manifest(), assets=assets)

    assert plan.confidence_level is MEASURED_REPLAY


def test_a_fallback_anywhere_downgrades_an_otherwise_physical_scenario() -> None:
    asset = trace_asset("unrelated-trace")
    binding = trace_binding(asset, gap_policy=GapPolicy.HOLD_LAST)
    spec = physical_scenario().model_copy(update={"data_bindings": (binding,)})

    plan = compile_scenario(
        spec, engine_manifest(), assets={(asset.asset_id, asset.version): asset}
    )

    assert plan.confidence_level is EXTRAPOLATED


# --------------------------------------------------------------------------
# What counts as evidence
# --------------------------------------------------------------------------


def test_a_bound_asset_nobody_replays_does_not_raise_confidence() -> None:
    asset = trace_asset("unreplayed-trace")
    binding = trace_binding(asset, node_ids=("t00",), interface_ids=("rf0",))
    spec = physical_scenario().model_copy(update={"data_bindings": (binding,)})

    plan = compile_scenario(
        spec, engine_manifest(), assets={(asset.asset_id, asset.version): asset}
    )

    assert plan.confidence_level is MODEL_ASSUMPTION


def test_only_receiving_interfaces_supply_channel_evidence() -> None:
    # a only transmits, so its PHYSICAL_MODEL interface never adjudicates a packet.
    profiles = {
        "measured": terminal_profile(channel_mode=MEASURED_SINR).model_copy(
            update={"profile_id": "measured"}
        ),
        "physical": terminal_profile().model_copy(update={"profile_id": "physical"}),
    }
    asset = trace_asset()
    spec = ScenarioSpec(
        scenario_id="uplink-replay",
        duration_s=5.0,
        environment=EnvironmentSpec(propagation=SYNTHETIC),
        node_profiles=profiles,
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="physical"),
            "b": HeterogeneousNodeSpec(node_id="b", profile_id="measured"),
        },
        logical_links={"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)},
        data_bindings=(trace_binding(asset, node_ids=("b",), interface_ids=("rf0",)),),
    )

    plan = compile_scenario(spec, engine_manifest(), assets={ASSET_KEY: asset})

    assert plan.confidence_level is MEASURED_REPLAY
