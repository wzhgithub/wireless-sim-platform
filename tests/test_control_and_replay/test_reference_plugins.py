"""GC-6 — the official reference plugins extend the platform with no engine change.

Every plugin kind is exercised through its public seam — ``ingest_asset``, ``compile_scenario``
with the real ``MaterializationRunner``, ``run_simulation`` and ``AnalyzerPlugin.analyze`` — and
the chain is run end to end: ``ScenarioGeneratorPlugin`` → ``MaterializedPlugin`` → compile twice
(first ``cache_hit=False``, then ``cache_hit=True``) → ``run_simulation`` under a
``ControlPolicyPlugin`` → ``AnalyzerPlugin``.
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest

from plugins_examples import (
    MESH_GENERATOR,
    PATCH_ANTENNA,
    PER_TARGET_MARL_POWER,
    RAY_TRACED_CHANNEL,
    official_manifests,
)
from plugins_examples.analyzers import ComparisonAnalyzerPlugin
from plugins_examples.channel_trace import RayTracedChannelPlugin, traced_path_loss_db
from plugins_examples.control_policies import (
    PerTargetMarlPowerPolicy,
    per_target_marl_power_manifest,
)
from plugins_examples.data_adapters import VendorTelemetryAdapter
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin, patch_gain_db
from plugins_examples.scenario_generator import MeshScenarioGenerator
from wsim.adapters import ingest_asset
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    DataAlignmentPolicy,
    ExecutionIsolation,
    MaterializedIrKind,
    NodeRole,
    PluginBinding,
    PluginManifest,
    ScenarioSpec,
    SchemaValidationError,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.contracts.protocols import MaterializedPlugin
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.materializer import MaterializationRunner, read_ir_parquet
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.store import SeededRng, SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    free_space_path_loss_db,
    interface,
    log_distance_path_loss_db,
    profile,
    read_control_log,
    read_trace,
    store_plan,
    terminal_profile,
    value_of,
)

MANIFESTS = official_manifests()
GENERATOR = (MESH_GENERATOR, "1.0.0")
PATCH = (PATCH_ANTENNA, "1.0.0")
CHANNEL = (RAY_TRACED_CHANNEL, "1.0.0")
MARL = (PER_TARGET_MARL_POWER, "1.0.0")


def manifests_of(*keys: tuple[str, str]) -> dict[tuple[str, str], PluginManifest]:
    return {key: MANIFESTS[key] for key in keys}


def materialize(
    store: SqliteArtifactStore, plugin: MaterializedPlugin, params: dict[str, Any]
) -> Any:
    key = PATCH if isinstance(plugin, DirectionalPatchAntennaPlugin) else CHANNEL
    return MaterializationRunner(store).resolve_or_materialize(
        plugin, MANIFESTS[key], params, {}, 42
    )


def ir_table(store: SqliteArtifactStore, artifact: Any) -> Any:
    return read_ir_parquet(
        store.verify_file_sha256(artifact.uri, artifact.artifact_sha256),
        expected_kind=artifact.kind,
    )


# --------------------------------------------------------------------------
# DataAdapterPlugin: a vendor telemetry log
# --------------------------------------------------------------------------

VENDOR_CSV = (
    "time_ms,radio_a,radio_b,port_a,port_b,rssi_dbm,noise_dbm,snr_db\n"
    "0,BS-1,MS-7,0,2,-71.3,-101.2,29.9\n"
    "250,BS-1,MS-7,0,2,-72.0,-101.0,29.0\n"
    "500,BS-1,MS-7,0,2,-73.5,-101.4,27.9\n"
)
VENDOR_BINDING = BindingMap(
    raw_to_node_id={"BS-1": "a", "MS-7": "b"},
    raw_to_interface_id={"0": "rf0", "2": "rf1"},
)


def ingest(store: SqliteArtifactStore, work_dir: Path, text: str = VENDOR_CSV) -> Any:
    raw = work_dir / "telemetry.csv"
    raw.write_text(text, encoding="utf-8")
    return ingest_asset(
        VendorTelemetryAdapter(),
        str(raw),
        "vendor-link-01",
        "1.0.0",
        VENDOR_BINDING,
        DataAlignmentPolicy(),
        store,
    )


def test_the_vendor_telemetry_adapter_ingests_a_custom_field_trace(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = ingest(store, work_dir)

    assert asset.kind.value == "link_loss_or_snr"
    assert (asset.has_reference_signal_power_s, asset.has_noise_plus_interference) == (True, True)
    assert asset.has_full_psd is False
    rows = pq.read_table(store.verify_file_sha256(asset.uri, asset.sha256)).to_pylist()
    assert [(row["sim_time_s"], row["src_node_id"], row["dst_node_id"]) for row in rows] == [
        (0.0, "a", "b"),
        (0.25, "a", "b"),
        (0.5, "a", "b"),
    ]
    assert [(row["src_interface_id"], row["dst_interface_id"]) for row in rows] == [
        ("rf0", "rf1")
    ] * 3
    # S(t) and N+I come from the vendor columns; the SINR is derived from them.
    assert [row["ref_signal_power_dbm"] for row in rows] == [-71.3, -72.0, -73.5]
    assert [row["sinr_db"] for row in rows] == pytest.approx([29.9, 29.0, 27.9])
    assert [row["sample_source"] for row in rows] == ["measured"] * 3


def test_ingesting_the_same_trace_again_is_an_idempotent_no_op(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    first = ingest(store, work_dir)

    assert ingest(store, work_dir) == first
    assert store.get_asset("vendor-link-01", "1.0.0") == first


def test_a_vendor_log_whose_snr_column_disagrees_with_its_own_columns_is_rejected(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    with pytest.raises(SchemaValidationError, match="disagree"):
        ingest(store, work_dir, VENDOR_CSV.replace("29.9", "35.9"))


def test_a_raw_radio_the_binding_map_does_not_know_is_never_passed_through(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    with pytest.raises(SemanticValidationError, match="MS-9"):
        ingest(store, work_dir, VENDOR_CSV.replace("MS-7", "MS-9"))


def test_the_ingested_asset_backs_a_measured_sinr_trace_under_co_channel_interference(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """``S(t)`` and ``N+I`` are present throughout, so the compiler accepts ``ΔPSD`` on the link."""
    asset = ingest(store, work_dir)
    slots = {"frame_duration_s": 0.05, "slots_per_frame": 10}
    builder = ScenarioBuilder("vendor-measured", duration_s=0.5).with_profiles(
        profile(
            "measured",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                stack_params={**slots, "tx_slots": [0]},
                channel_mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
            ),
        ),
        profile(
            "measured-peer",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                stack_params={**slots, "tx_slots": [5]},
                channel_mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
            ),
        ),
        profile(
            "talker", NodeRole.TERMINAL, interface("rf0", stack_params={**slots, "tx_slots": [0]})
        ),
        profile(
            "listener", NodeRole.TERMINAL, interface("rf0", stack_params={**slots, "tx_slots": [6]})
        ),
    )
    builder.with_node("a", "measured", (0.0, 0.0, 1.5))
    builder.with_node("b", "measured-peer", (60.0, 0.0, 1.5))
    builder.with_node("x", "talker", (160.0, 0.0, 1.5))
    builder.with_node("y", "listener", (220.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_link("x", "y")
    builder.with_data_binding(asset, VENDOR_BINDING)

    plan = compile_scenario(
        builder.build(),
        reference_capability_manifest(),
        assets={(asset.asset_id, asset.version): asset},
    )

    assert plan.resolved_assets == (asset,)
    # Two measured receivers and one physical-model receiver: measured evidence mixed with a model.
    assert plan.confidence_level.value == "hybrid_calibrated"


# --------------------------------------------------------------------------
# MaterializedPlugin: the patch antenna
# --------------------------------------------------------------------------


def test_the_patch_antenna_writes_a_canonical_gain_grid_and_hits_the_cache_on_reuse(
    store: SqliteArtifactStore,
) -> None:
    plugin = DirectionalPatchAntennaPlugin()
    first = materialize(store, plugin, {})
    second = materialize(store, plugin, {})

    assert first.kind is MaterializedIrKind.ANTENNA_GAIN_GRID and first.cache_hit is False
    assert second.cache_hit is True and second.ir_id == first.ir_id
    table = ir_table(store, first)
    assert table.num_rows == 19 * 12  # theta every 10 degrees (0..180), phi every 30 degrees
    theta = table.column("theta_deg").to_numpy()
    gain = table.column("gain_db").to_numpy()
    assert float(gain[theta == 0.0].mean()) == pytest.approx(9.0)  # peak gain on boresight
    assert float(np.ptp(gain[theta == 0.0])) == 0.0  # the same at every azimuth about it
    assert float(gain[theta == 90.0][0]) == pytest.approx(9.0 - 25.0)  # the ground-plane floor
    # 3 dB below the peak at the edge of the declared beamwidth.
    assert float(patch_gain_db(np.array([32.5]))[0]) == pytest.approx(6.0, abs=1e-9)


def test_a_different_invocation_of_the_antenna_is_materialized_anew(
    store: SqliteArtifactStore,
) -> None:
    plugin = DirectionalPatchAntennaPlugin()
    wide = materialize(store, plugin, {"beamwidth_3db_deg": 90.0})

    assert wide.cache_hit is False
    assert wide.ir_id != materialize(store, plugin, {}).ir_id


def test_the_engine_reads_the_custom_antenna_through_the_plan(store: SqliteArtifactStore) -> None:
    """No engine change: a plugin binding supplies the grid the engine's directional slot reads."""
    builder = ScenarioBuilder("patch-link", duration_s=0.15).with_profiles(
        terminal_profile(
            "node-a",
            antenna="ant.directional.v1",
            antenna_params={"pointing_az_deg": 0.0},
            stack_params={"frame_duration_s": 0.05, "slots_per_frame": 10, "tx_slots": [0]},
        ),
        terminal_profile(
            "node-b",
            antenna="ant.directional.v1",
            antenna_params={"pointing_az_deg": 180.0},
            stack_params={"frame_duration_s": 0.05, "slots_per_frame": 10, "tx_slots": [5]},
        ),
    )
    builder.with_node("a", "node-a", (0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b")
    builder.bindings["patch-antenna"] = PluginBinding(
        instance_id="patch-antenna", plugin_id=PATCH_ANTENNA, plugin_version="1.0.0"
    )
    plan = compile_scenario(
        builder.build(),
        reference_capability_manifest(),
        plugins=manifests_of(PATCH),
        materialized_plugins={PATCH: DirectionalPatchAntennaPlugin()},
        materializer=MaterializationRunner(store),
        store=store,
    )
    assert [artifact.kind for artifact in plan.materialized_irs] == [
        MaterializedIrKind.ANTENNA_GAIN_GRID
    ]

    manifest_run = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)

    records = [r for r in read_trace(manifest_run, store) if r.src_node_id == "a"]
    # Both ends are on each other's boresight: +9 dB at the transmitter and +9 dB at the receiver.
    assert records and all(
        value_of(record, "rx_power_dbm")
        == pytest.approx(20.0 + 9.0 + 9.0 - log_distance_path_loss_db(60.0, 2.4e9))
        for record in records
    )


# --------------------------------------------------------------------------
# MaterializedPlugin: the ray-traced channel shim
# --------------------------------------------------------------------------

LINK: dict[str, Any] = {
    "src_node_id": "a",
    "src_interface_id": "rf0",
    "dst_node_id": "b",
    "dst_interface_id": "rf0",
    "distance_m": 60.0,
    "src_height_m": 1.5,
    "dst_height_m": 1.5,
}
CHANNEL_PARAMS: dict[str, Any] = {
    "links": [LINK],
    "frequency_hz": 2.4e9,
    "sample_times_s": [0.0, 1.0],
    "backend": "numpy",
}


def test_the_ray_traced_channel_writes_a_canonical_trace_and_hits_the_cache(
    store: SqliteArtifactStore,
) -> None:
    plugin = RayTracedChannelPlugin()
    first = materialize(store, plugin, CHANNEL_PARAMS)
    second = materialize(store, plugin, CHANNEL_PARAMS)

    assert first.kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR and first.cache_hit is False
    assert second.cache_hit is True and second.artifact_sha256 == first.artifact_sha256
    table = ir_table(store, first).sort_by([("sim_time_s", "ascending")])
    assert table.num_rows == 2
    assert table.column("sim_time_s").to_pylist() == [0.0, 1.0]
    assert table.column("sample_source").to_pylist() == ["model", "model"]
    assert table.column("src_node_id").to_pylist() == ["a", "a"]
    # The direct ray alone is free space; the ground and scattered rays only add received power.
    direct_only = traced_path_loss_db(
        np.array([[60.0]]),
        np.array([[1.5, 1.5]]),
        frequency_hz=2.4e9,
        scatterers=np.zeros((1, 0, 2)),
        ground_reflection=0.0,
    )
    assert float(direct_only[0, 0]) == pytest.approx(free_space_path_loss_db(60.0, 2.4e9), abs=1e-9)
    # The ground ray and the scattered rays arrive with power of their own: less loss, not more.
    assert all(
        value < float(direct_only[0, 0]) for value in table.column("path_loss_db").to_pylist()
    )


def test_a_cuda_backend_that_is_not_installed_is_refused_never_silently_replaced(
    store: SqliteArtifactStore,
) -> None:
    if importlib.util.find_spec("cupy") is not None:
        pytest.skip("CuPy is installed on this host")
    with pytest.raises(SemanticValidationError, match="not installed"):
        materialize(store, RayTracedChannelPlugin(), {**CHANNEL_PARAMS, "backend": "cupy"})


def test_the_engine_reads_the_traced_channel_as_a_measured_loss_authority(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = ingest(store, work_dir)
    slots = {"frame_duration_s": 0.05, "slots_per_frame": 10}
    builder = ScenarioBuilder("traced-link", duration_s=1.0).with_profiles(
        profile(
            "traced",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                stack_params={**slots, "tx_slots": [0]},
                channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
            ),
        ),
        profile(
            "traced-peer",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                stack_params={**slots, "tx_slots": [5]},
                channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
            ),
        ),
    )
    builder.with_propagation("prop.passthrough.v1")
    builder.with_node("a", "traced", (0.0, 0.0, 1.5))
    builder.with_node("b", "traced-peer", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b")
    builder.with_data_binding(asset, VENDOR_BINDING)
    builder.bindings["channel"] = PluginBinding(
        instance_id="channel",
        plugin_id=RAY_TRACED_CHANNEL,
        plugin_version="1.0.0",
        params=CHANNEL_PARAMS,
    )
    plan = compile_scenario(
        builder.build(),
        reference_capability_manifest(),
        plugins=manifests_of(CHANNEL),
        materialized_plugins={CHANNEL: RayTracedChannelPlugin()},
        materializer=MaterializationRunner(store),
        assets={(asset.asset_id, asset.version): asset},
        store=store,
    )

    manifest_run = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)

    (traced,) = plan.materialized_irs
    loss_db = ir_table(store, traced).column("path_loss_db")[0].as_py()
    records = read_trace(manifest_run, store)
    assert records and all(
        value_of(record, "rx_power_dbm") == pytest.approx(20.0 - loss_db) for record in records
    )
    # Every receiver adjudicates from a trace, but the trace itself is a model (no measured asset
    # calibrated it): the compiler grades that mix as hybrid, calibrated.
    assert manifest_run.confidence_level.value == "hybrid_calibrated"
    assert manifest_run.materialized_ir_digests == {traced.ir_id: traced.artifact_sha256}


# --------------------------------------------------------------------------
# ScenarioGeneratorPlugin
# --------------------------------------------------------------------------


def generate(**params: Any) -> ScenarioSpec:
    seed = params.get("base_seed", 42)
    return MeshScenarioGenerator().generate(params, SeededRng(seed, "scenario"))


def test_the_generator_lays_out_at_least_64_heterogeneous_nodes_and_they_compile() -> None:
    spec = generate()

    assert len(spec.nodes) == 64
    roles = {spec.node_profiles[node.profile_id].role.value for node in spec.nodes.values()}
    assert roles == {"terminal", "relay", "gateway", "passive_monitor"}
    assert len(spec.logical_links) == 124  # about 2N Logical Links
    bands = {
        interface.band_center_hz
        for profile_ in spec.node_profiles.values()
        for interface in profile_.interfaces
    }
    assert bands == {2.4e9, 5.8e9}
    plan = compile_scenario(spec, reference_capability_manifest(), plugins=manifests_of(GENERATOR))

    assert plan.expanded_scenario == spec


def test_generation_is_a_pure_function_of_its_parameters_and_its_seed() -> None:
    assert sha256_canonical(generate()) == sha256_canonical(generate())
    assert sha256_canonical(generate()) != sha256_canonical(generate(base_seed=43))
    assert sha256_canonical(generate()) != sha256_canonical(generate(clusters=5))


def test_the_generator_can_add_a_jammer_and_directional_backhaul_antennas() -> None:
    spec = generate(with_jammer=True, directional_backhaul=True)

    assert list(spec.jammers) == ["mesh-jammer"]
    relays = [node for node in spec.nodes.values() if node.profile_id.startswith("mesh-relay-")]
    assert len(relays) == 4
    for relay in relays:
        backhaul = spec.node_profiles[relay.profile_id].interfaces[1]
        assert backhaul.antenna.type == "ant.directional.v1"
        x, y, _ = relay.position_m
        towards_centre = math.degrees(math.atan2(-y, -x)) % 360.0
        pointing = backhaul.antenna.params["pointing_az_deg"]
        assert abs((pointing - towards_centre + 180.0) % 360.0 - 180.0) == pytest.approx(
            0.0,
            abs=5.0,
        )
    compile_scenario(spec, reference_capability_manifest(), plugins=manifests_of(GENERATOR))


# --------------------------------------------------------------------------
# GC-6 end to end
# --------------------------------------------------------------------------


def compile_mesh(store: SqliteArtifactStore, *, control: str, duration_s: float = 1.0) -> BuildPlan:
    """Compile the generated mesh with the patch-antenna plugin bound into the plan."""
    spec = generate(control=control, duration_s=duration_s, directional_backhaul=True)
    spec = spec.model_copy(
        update={
            "plugin_bindings": {
                **spec.plugin_bindings,
                "patch-antenna": PluginBinding(
                    instance_id="patch-antenna",
                    plugin_id=PATCH_ANTENNA,
                    plugin_version="1.0.0",
                ),
            }
        }
    )
    return compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=manifests_of(GENERATOR, PATCH, MARL),
        materialized_plugins={PATCH: DirectionalPatchAntennaPlugin()},
        materializer=MaterializationRunner(store),
        store=store,
    )


def test_the_whole_chain_compiles_twice_hits_the_cache_runs_under_control_and_is_analysed(
    store: SqliteArtifactStore,
) -> None:
    first = compile_mesh(store, control="marl_power")
    second = compile_mesh(store, control="marl_power")

    # Materialization cache: computed once, then served — without changing the plan's identity.
    (artifact,) = first.materialized_irs
    (cached,) = second.materialized_irs
    assert artifact.cache_hit is False
    assert cached.cache_hit is True and cached.ir_id == artifact.ir_id
    assert second.build_plan_digest == first.build_plan_digest
    # The plan locks what the scenario itself depends on — the antenna it binds and the policy it
    # schedules — not the generator that produced the scenario.
    assert [plugin.plugin_id for plugin in first.resolved_plugins] == [
        PATCH_ANTENNA,
        PER_TARGET_MARL_POWER,
    ]

    pool = SharedGpuInferencePool(max_slots=2, policies={MARL: PerTargetMarlPowerPolicy})
    try:
        controlled = run_simulation(
            store_plan(first, store),
            ReferenceDiscreteEventAdapter(),
            store,
            control_hook=TickBatchedControlBridge(first, manifests_of(MARL), gpu_pool=pool),
        )
    finally:
        pool.close()
    assert pool.stats().total_batches_served == 5  # one batch every 200 ms of the 1 s run
    uncontrolled = run_simulation(
        store_plan(compile_mesh(store, control="none"), store),
        ReferenceDiscreteEventAdapter(),
        store,
    )

    assert controlled.metrics_summary.control_decisions_count == 5
    assert controlled.metrics_summary.control_fallback_count == 0
    report = ComparisonAnalyzerPlugin(baseline=uncontrolled).analyze(controlled, store.root)

    assert report["schema"] == "wsim.analysis.comparison/1"
    assert report["comparison"]["verdict"] in {"improved", "unchanged", "regressed"}
    metrics = report["metrics"]
    assert metrics["packets_sent"] == controlled.metrics_summary.total_e2e_packets_sent
    assert metrics["failure_reasons"] == controlled.metrics_summary.failure_reason_counts
    assert report["control"] == {"decisions": 5, "fallbacks": 0}
    assert metrics["packets_delivered"] == controlled.metrics_summary.total_e2e_packets_delivered


def test_the_marl_power_policy_serves_every_interface_of_its_scope_through_the_pool(
    store: SqliteArtifactStore,
) -> None:
    plan = compile_mesh(store, control="marl_power", duration_s=0.3)
    pool = SharedGpuInferencePool(max_slots=1, policies={MARL: PerTargetMarlPowerPolicy})
    try:
        manifest_run = run_simulation(
            store_plan(plan, store),
            ReferenceDiscreteEventAdapter(),
            store,
            control_hook=TickBatchedControlBridge(plan, manifests_of(MARL), gpu_pool=pool),
        )
    finally:
        pool.close()

    entries = read_control_log(manifest_run, store)
    assert [entry.sim_time_s for entry in entries] == [0.0, 0.2]
    # Subnet alpha holds 32 terminals, 4 dual-interface relays and 2 monitors: one batched call
    # serves its 42 Radio Interfaces, one action each.
    assert all(len(entry.actions) == 42 for entry in entries)
    assert {action.target_id for action in entries[0].actions} >= {
        "iface:a00:rf0",
        "iface:r0:rf0",
        "iface:r0:rf1",
        "iface:m0:rf0",
    }
    writes = [action.knob_writes for entry in entries for action in entry.actions]
    assert all(set(write) == {"radio.tx_power_dbm", "radio.mcs"} for write in writes)
    assert all(
        isinstance(write["radio.mcs"], int) and 0 <= write["radio.mcs"] < 5 for write in writes
    )
    assert all(float(write["radio.tx_power_dbm"]).is_integer() for write in writes)  # a dB grid


def test_every_official_manifest_validates_against_its_kind() -> None:
    kinds = {manifest.kind.value for manifest in MANIFESTS.values()}

    assert kinds == {
        "data_adapter",
        "materialized_model",
        "scenario_generator",
        "control_policy",
        "analyzer",
    }


def run_marl(store: SqliteArtifactStore, isolation: ExecutionIsolation) -> Any:
    """Run the generated mesh under the MARL policy in the requested isolation."""
    manifest = per_target_marl_power_manifest(isolation=isolation).model_copy(
        update={"timeout_ms": 5000}
    )
    plan = compile_scenario(
        generate(control="marl_power", duration_s=0.3),
        reference_capability_manifest(),
        plugins={**manifests_of(GENERATOR), MARL: manifest},
    )
    store.save_build_plan(plan)
    if isolation is ExecutionIsolation.SHARED_GPU_POOL:
        pool = SharedGpuInferencePool(max_slots=1, policies={MARL: PerTargetMarlPowerPolicy})
        try:
            bridge = TickBatchedControlBridge(plan, {MARL: manifest}, gpu_pool=pool)
            return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
        finally:
            pool.close()
    plugins = (
        {MARL: PerTargetMarlPowerPolicy()} if isolation is ExecutionIsolation.IN_PROCESS else {}
    )
    bridge = TickBatchedControlBridge(plan, {MARL: manifest}, plugins=plugins)
    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)


def test_the_marl_power_policy_gives_the_same_run_in_every_isolation(
    store: SqliteArtifactStore,
) -> None:
    """Its actions are quantised and its draws are seeded, so the isolation changes nothing."""
    runs = {
        isolation: run_marl(store, isolation)
        for isolation in (
            ExecutionIsolation.IN_PROCESS,
            ExecutionIsolation.SUBPROCESS_IPC,
            ExecutionIsolation.SHARED_GPU_POOL,
        )
    }

    reference = runs[ExecutionIsolation.IN_PROCESS]
    for isolation, manifest_run in runs.items():
        assert manifest_run.metrics_summary == reference.metrics_summary, isolation
        assert manifest_run.artifact_checksums == reference.artifact_checksums, isolation
    assert reference.metrics_summary.control_fallback_count == 0
