"""GC-6 — extending the platform without touching the ``Simulation Engine``.

A ``Scenario Preset`` gives two terminals a directional antenna the engine does not ship, and a
``Materialized Plugin`` (the official patch antenna) computes the gain grid the engine then reads.
The grid is computed once: the second run takes it from the ``MaterializationCache``. And none of
it is tied to one engine build — the same plugins compile unchanged against a minor upgrade of the
``Engine Capability Manifest``, and are refused against a major one.
"""

from __future__ import annotations

from functools import partial

import pytest

from plugins_examples import PATCH_ANTENNA
from wsim.contracts import (
    EngineCapabilityManifest,
    JobStatus,
    MaterializedIrKind,
    ScenarioPreset,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.gateway import GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    SLOT,
    CountingMaterializedPlugin,
    ScenarioBuilder,
    UpgradedEngine,
    golden_plugins,
    make_access_token,
    make_service,
    make_user,
    packet_records,
    path_loss_db,
    small_marl_mesh,
    terminal_profile,
    upgraded_manifest,
    value_of,
)

#: On-boresight gain of the official patch antenna, at the transmitter and at the receiver.
PATCH_GAIN_DB = 9.0


def directional_preset() -> ScenarioPreset:
    """A ``Scenario Preset`` that equips the link's ends with directional antennas."""
    return ScenarioPreset(
        preset_id="gc6.directional-link",
        version="1.0.0",
        node_profiles={
            "node-a": terminal_profile(
                "node-a",
                antenna="ant.directional.v1",
                antenna_params={"pointing_az_deg": 0.0},
                stack_params={**SLOT, "tx_slots": [0]},
            ),
            "node-b": terminal_profile(
                "node-b",
                antenna="ant.directional.v1",
                antenna_params={"pointing_az_deg": 180.0},
                stack_params={**SLOT, "tx_slots": [5]},
            ),
        },
    )


def extended_link() -> ScenarioSpec:
    """The link, composed from the preset, with the patch-antenna plugin bound into the plan."""
    return (
        ScenarioBuilder("gc-6-link", duration_s=0.3)
        .with_preset(directional_preset())
        .with_node("a", "node-a", (0.0, 0.0, 1.5))
        .with_node("b", "node-b", (60.0, 0.0, 1.5))
        .with_link("a", "b")
        .with_flow("f", "a", "b")
        .with_binding("patch-antenna", PATCH_ANTENNA)
        .build()
    )


def test_gc6a_a_preset_and_a_materialized_plugin_extend_the_platform_through_the_gateway(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    scenario = extended_link()

    # Compilation materializes the plugin's gain grid once.
    first_compilation = gateway.validate(scenario)
    assert first_compilation.valid and first_compilation.build_plan is not None
    (grid,) = first_compilation.build_plan.materialized_irs
    assert grid.kind is MaterializedIrKind.ANTENNA_GAIN_GRID and grid.cache_hit is False
    assert [summary.sha256 for summary in gateway.list_presets()] == [
        sha256_canonical(directional_preset())
    ]

    job = gateway.wait_for_job(gateway.submit_scenario(scenario).job_id)

    assert job.status is JobStatus.SUCCEEDED and job.target_ref_id
    manifest = gateway.get_run(job.target_ref_id)
    # The engine read the plugin's grid: both ends are on each other's boresight.
    for record in packet_records(store, manifest):
        assert value_of(record, "rx_power_dbm") == pytest.approx(
            20.0 + 2 * PATCH_GAIN_DB - path_loss_db(60.0)
        )
    assert list(manifest.materialized_ir_digests) == [grid.ir_id]
    assert [plugin.plugin_id for plugin in manifest.locked_plugins] == [PATCH_ANTENNA]

    # The second compilation finds the grid in the cache and plans the very same run.
    second_compilation = gateway.validate(scenario)
    assert second_compilation.build_plan is not None
    (cached,) = second_compilation.build_plan.materialized_irs
    assert cached.cache_hit is True and cached.ir_id == grid.ir_id
    assert cached.artifact_sha256 == grid.artifact_sha256
    assert second_compilation.build_plan.build_plan_digest == (
        first_compilation.build_plan.build_plan_digest
    )


@pytest.fixture(autouse=True)
def preset_registered(store: SqliteArtifactStore) -> None:
    """Every GC-6 case composes its scenario from the preset, so the store must hold it."""
    store.register_preset(directional_preset())


def test_gc6b_the_second_run_computes_no_materialized_ir(store: SqliteArtifactStore) -> None:
    counting = CountingMaterializedPlugin()
    executor = RunExecutor(plugins=golden_plugins(store, materialized=counting))

    first = executor.run_scenario(extended_link(), store)
    second = executor.run_scenario(extended_link(), store)

    assert counting.calls == 1
    assert second == first  # the same inputs address the same run, bytes included
    assert executor.compile(extended_link(), store).materialized_irs[0].cache_hit is True


# --------------------------------------------------------------------------
# Engine Capability Manifest upgrades
# --------------------------------------------------------------------------


def test_gc6c_plugins_compile_unchanged_against_a_minor_engine_upgrade(
    store: SqliteArtifactStore,
) -> None:
    api = "1.1.0"
    executor = RunExecutor(
        capability=upgraded_manifest(api),
        engine_factory=partial(UpgradedEngine, api),
        plugins=golden_plugins(store),
    )
    service = make_service(store, executor=executor)
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        published: EngineCapabilityManifest = gateway.capabilities()
        validated = gateway.validate(extended_link())
        job = gateway.wait_for_job(gateway.submit_scenario(small_marl_mesh(duration_s=0.3)).job_id)
    service.close()

    # The engine grew: one more primitive and one more Control Knob than before.
    assert published.engine_capability_api == api
    assert "radio.beam_index" in {knob.knob_id for knob in published.knobs}
    assert "ant.hybrid_beam.v1" in {primitive.primitive_id for primitive in published.primitives}
    # The official plugins, bound to ``>=1.0.0,<2.0.0``, compile against it without any edit.
    assert validated.valid and validated.build_plan is not None
    assert validated.build_plan.engine_capability_api == api
    assert job.status is JobStatus.SUCCEEDED and job.target_ref_id
    assert store.get_run_manifest(job.target_ref_id).engine_capability_api == api


def test_gc6c_a_major_engine_upgrade_refuses_plugins_bound_below_it(
    store: SqliteArtifactStore,
) -> None:
    from wsim.contracts import CapabilityMismatchError

    api = "2.0.0"
    executor = RunExecutor(
        capability=upgraded_manifest(api),
        engine_factory=partial(UpgradedEngine, api),
        plugins=golden_plugins(store),
    )
    service = make_service(store, executor=executor)
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        validation = gateway.validate(extended_link())
        with pytest.raises(CapabilityMismatchError) as refused:
            gateway.submit_scenario(extended_link())
    service.close()

    assert validation.valid is False and validation.error is not None
    assert validation.error.error_code == "CAPABILITY_MISMATCH"
    assert refused.value.http_status == 422
