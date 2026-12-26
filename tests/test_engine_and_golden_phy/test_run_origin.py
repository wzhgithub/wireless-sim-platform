"""What a run says of the machine and of the tool that made it (ADR-0016, Q4): the GPU and the
CUDA version of the host, and who computed the channel traces the run used.

The GPU is learned through PyTorch, as the inference pool learns it, and a run on a host without
one says so and succeeds. Who computed a channel trace is read from the trace itself — the
built-in ray caster and the Sionna RT adapter each name themselves in the file they write — so
the manifest says ``sionna_rt`` where Sionna RT traced, the built-in ray caster where it answered
in Sionna RT's place (and why), a measurement where the trace replays one, and an estimate where
no trace stands behind the channel at all.

Seams: S1 (``compile_scenario`` materializes the trace) and S2 (``SimulationRunner``).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from test_engine_ref_twin.support import SHORT_PACKET_BYTES, access_profile
from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

from plugins_examples.geometry_propagation import (
    GeometryPropagationMaterializer,
    geometry_propagation_manifest,
)
from plugins_examples.sionna_rt_adapter import SionnaRtMaterializer, sionna_rt_manifest
from test_engine_and_golden_phy.support import (
    RecordingEngine,
    ScenarioBuilder,
    compile_plan,
    constant_loss_rows,
    measured_asset,
    measured_link_scenario,
    run,
    single_link_scenario,
    store_channel_trace,
    store_plan,
    trace_row,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    BuildPlan,
    CapabilityMismatchError,
    ChannelAuthorityMode,
    CollectedDataAsset,
    DataAssetKind,
    DataBindingEntry,
    EngineExecutionError,
    GapPolicy,
    MaterializedIrKind,
    PluginBinding,
    PluginManifest,
    RunManifest,
    RunnerState,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.gpu_pool import ComputeDevice
from wsim.materializer import MaterializationRunner
from wsim.runtime import SimulationRunner
from wsim.store import SqliteArtifactStore

FREQUENCY_HZ = 2.4e9
AT_GROUND = (0.0, 0.0, 1.5)
FAR_END = (100.0, 0.0, 1.5)
NO_GPU = ComputeDevice(backend="numpy", device="cpu", numpy_version="2.0.0")
RTX_5090 = ComputeDevice(
    backend="torch-cuda",
    device="cuda:0",
    gpu_model="NVIDIA GeForce RTX 5090",
    torch_version="2.9.0",
    cuda_version="12.8",
    numpy_version="2.0.0",
)
GEOMETRY = geometry_propagation_manifest()
SIONNA_RT = sionna_rt_manifest()
#: A run's record as the platform wrote it before a manifest said who computed its channel: the
#: fields its model had then, ``gpu_model`` and ``cuda_version`` among them, left empty because
#: nothing filled them; and none of those added since.
MANIFEST_BEFORE_DATA_ORIGIN: dict[str, Any] = {
    "run_id": "run-before",
    "scenario_id": "smoke-64",
    "engine_image_digest": "sha256:" + "0" * 64,
    "ns3_baseline_id": "wsim-reference-python-1.0.0",
    "engine_capability_api": "1.0.0",
    "sdk_version": "1.0.0",
    "cpu_arch": "darwin/arm64",
    "gpu_model": None,
    "cuda_version": None,
    "scenario_canonical_digest": "a" * 64,
    "build_plan_digest": "b" * 64,
    "runner_state": "succeeded",
    "termination_reason": "completed",
}


# --------------------------------------------------------------------------
# The GPU and the CUDA version of the host
# --------------------------------------------------------------------------


def single_link_plan(store: SqliteArtifactStore) -> Any:
    return store_plan(compile_plan(single_link_scenario()), store)


def run_on(device: ComputeDevice, plan: Any, store: SqliteArtifactStore) -> RunManifest:
    """One run of ``plan`` on the reference engine of a host whose device is ``device``."""
    return SimulationRunner(compute_device=device)(plan, ReferenceDiscreteEventAdapter(), store)


def test_a_run_on_a_host_without_a_gpu_records_the_absence_and_succeeds(
    store: SqliteArtifactStore,
) -> None:
    manifest = run_on(NO_GPU, single_link_plan(store), store)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert manifest.gpu_model is None
    assert manifest.cuda_version is None


def test_a_run_asks_the_host_itself_when_it_is_not_told(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a device given, the runner learns the host's as the inference pool does. The host
    is pinned to one with a GPU, so the test says the same wherever it runs."""
    monkeypatch.setattr("wsim.runtime.runner.detect_compute_device", lambda: RTX_5090)

    manifest = run(single_link_plan(store), store)

    assert (manifest.gpu_model, manifest.cuda_version) == ("NVIDIA GeForce RTX 5090", "12.8")


def test_a_host_that_reports_a_gpu_is_named_in_the_manifest_of_its_runs(
    store: SqliteArtifactStore,
) -> None:
    manifest = run_on(RTX_5090, single_link_plan(store), store)

    assert manifest.gpu_model == "NVIDIA GeForce RTX 5090"
    assert manifest.cuda_version == "12.8"
    # The store keeps both in the run's own columns, and reads them back with the manifest.
    with closing(sqlite3.connect(store.db_path)) as raw:
        row = raw.execute(
            "SELECT gpu_model, cuda_version FROM runs WHERE run_id=?", (manifest.run_id,)
        ).fetchone()
    assert tuple(row) == ("NVIDIA GeForce RTX 5090", "12.8")
    kept = store.get_run_manifest(manifest.run_id)
    assert (kept.gpu_model, kept.cuda_version) == ("NVIDIA GeForce RTX 5090", "12.8")


def test_a_run_that_fails_names_the_host_it_ran_on(store: SqliteArtifactStore) -> None:
    """Whichever way a run ends, its record names the machine it ran on."""
    runner = SimulationRunner(compute_device=RTX_5090)
    engine = RecordingEngine(fail_in="step_until")

    with pytest.raises(Exception):  # noqa: B017 - which error stops it is not this test's subject
        runner(single_link_plan(store), engine, store)

    assert runner.manifest is None  # a run that failed hands its record to the store, not back
    kept = store.get_run_manifest(runner.run_id or "")
    assert kept.runner_state is RunnerState.RUN_FAILED
    assert (kept.gpu_model, kept.cuda_version) == ("NVIDIA GeForce RTX 5090", "12.8")
    assert kept.tracers == ("estimate",)


@dataclass
class EngineThatLosesTheTrace(RecordingEngine):
    """A recording engine that makes every channel trace handed to it unreadable as it builds the
    scenario, then fails where it was told to: a trace verified at the start of the run that
    cannot be read at its end."""

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        super().prepare(build_plan, ir_paths, seed)
        for path in ir_paths.values():
            path.write_bytes(b"not a parquet file")


def test_a_failed_run_whose_traces_cannot_be_read_keeps_its_own_error_and_its_record(
    store: SqliteArtifactStore,
) -> None:
    """The record of a failed run says who computed its channel, which is read from its traces.
    When a trace cannot be read, the run still ends with its own error and not with the reading,
    its record is still written — without that part — and a note on the error says why."""
    plan = traced_link_plan(
        store, (GEOMETRY, GeometryPropagationMaterializer(), link_params([0.0, 1.0]))
    )
    runner = SimulationRunner(compute_device=RTX_5090)

    with pytest.raises(EngineExecutionError, match="engine exploded") as stopped:
        runner(plan, EngineThatLosesTheTrace(fail_in="step_until"), store)

    cause = stopped.value.__cause__
    assert any(
        "the channel traces could not be read" in note for note in getattr(cause, "__notes__", [])
    )
    kept = store.get_run_manifest(str(runner.run_id))
    assert kept.runner_state is RunnerState.RUN_FAILED
    assert kept.termination_reason.startswith(RunnerState.RUN_FAILED.value + ":")
    assert kept.tracers == ()
    assert (kept.gpu_model, kept.cuda_version) == ("NVIDIA GeForce RTX 5090", "12.8")


# --------------------------------------------------------------------------
# Who computed the channel traces the run used
# --------------------------------------------------------------------------


def traced_link_plan(
    store: SqliteArtifactStore,
    *tracers: tuple[Any, Any, dict[str, Any]],
    requires_sionna_rt: bool = False,
) -> Any:
    """A link measured by one channel trace for each ``(manifest, materializer, params)`` given,
    each computed by its own plugin; the scenario requires Sionna RT when asked to."""
    bindings = [(manifest, params) for manifest, _, params in tracers]
    plan = compile_scenario(
        traced_link_scenario(bindings).model_copy(
            update={"requires_sionna_rt": requires_sionna_rt}
        ),
        reference_capability_manifest(),
        plugins={(manifest.plugin_id, manifest.version): manifest for manifest, _, _ in tracers},
        assets={("site", "1.0.0"): _site_asset()},
        materialized_plugins={
            (manifest.plugin_id, manifest.version): materializer
            for manifest, materializer, _ in tracers
        },
        materializer=MaterializationRunner(store),
    )
    kinds = [item.kind for item in plan.materialized_irs]
    assert kinds == [MaterializedIrKind.CHANNEL_TRACE_TENSOR] * len(tracers)
    return store_plan(plan, store)


def traced_link_scenario(bindings: list[tuple[Any, dict[str, Any]]]) -> Any:
    """A link ``a -> b`` measured by channel traces, one tracing plugin binding for each."""
    builder = ScenarioBuilder("traced-link", duration_s=0.2)
    builder.with_propagation("prop.passthrough.v1", interference_coupling_exponent=3.0)
    builder.with_profiles(
        access_profile(
            "pair",
            stack_params={"frame_duration_s": 0.01, "slots_per_frame": 10},
            channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        )
    )
    builder.with_node("a", "pair", position=AT_GROUND)
    builder.with_node("b", "pair", position=FAR_END)
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.data_bindings.append(
        DataBindingEntry(
            asset_id="site",
            asset_version="1.0.0",
            binding_map=BindingMap(raw_to_node_id={"a": "a", "b": "b"}),
        )
    )
    for index, (manifest, params) in enumerate(bindings):
        builder.plugin_bindings[f"trace-{index}"] = PluginBinding(
            instance_id=f"trace-{index}",
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            params=params,
        )
    return builder.build()


def link_params(sample_times_s: list[float]) -> dict[str, Any]:
    return {
        "frequency_hz": FREQUENCY_HZ,
        "sample_times_s": sample_times_s,
        "links": [
            {
                "src_node_id": "a",
                "src_interface_id": "rf0",
                "dst_node_id": "b",
                "dst_interface_id": "rf0",
                "src_position_m": list(AT_GROUND),
                "dst_position_m": list(FAR_END),
            }
        ],
        "obstacles": [],
    }


def _site_asset() -> CollectedDataAsset:
    return CollectedDataAsset(
        asset_id="site",
        version="1.0.0",
        uri="memory://site",
        sha256="0" * 64,
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
    )


def test_a_trace_computed_by_the_built_in_caster_names_it_in_the_manifest(
    store: SqliteArtifactStore,
) -> None:
    plan = traced_link_plan(
        store, (GEOMETRY, GeometryPropagationMaterializer(), link_params([0.0, 1.0]))
    )

    manifest = run(plan, store)

    assert manifest.tracers == ("builtin_ray_caster",)
    assert manifest.tracer_fallback_reasons == ()


def test_a_trace_computed_by_sionna_rt_names_it_in_the_manifest(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, FakeSionnaRt())

    plan = traced_link_plan(store, (SIONNA_RT, SionnaRtMaterializer(), link_params([0.0, 1.0])))

    manifest = run(plan, store)

    assert manifest.tracers == ("sionna_rt",)
    assert manifest.tracer_fallback_reasons == ()


def test_a_trace_sionna_rt_was_asked_of_but_did_not_compute_names_the_caster_and_why(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback stays; the run says it fell back, and why."""
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)

    plan = traced_link_plan(store, (SIONNA_RT, SionnaRtMaterializer(), link_params([0.0, 1.0])))

    manifest = run(plan, store)

    assert manifest.tracers == ("builtin_ray_caster",)
    assert manifest.tracer_fallback_reasons == ("sionna_rt_not_installed",)


def test_a_scenario_that_switches_sionna_rt_off_names_the_caster_and_no_fallback(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``use_sionna_rt`` false asks for the built-in ray caster by name, where Sionna RT is
    installed or not: the run names the caster, and nothing fell back."""
    install(monkeypatch, FakeSionnaRt())

    plan = traced_link_plan(
        store,
        (SIONNA_RT, SionnaRtMaterializer(), {**link_params([0.0, 1.0]), "use_sionna_rt": False}),
    )

    manifest = run(plan, store)

    assert manifest.tracers == ("builtin_ray_caster",)
    assert manifest.tracer_fallback_reasons == ()


def test_a_run_with_no_channel_trace_is_an_estimate(store: SqliteArtifactStore) -> None:
    """Without a trace the engine computes the channel from its propagation model."""
    manifest = run(single_link_plan(store), store)

    assert manifest.tracers == ("estimate",)
    assert manifest.tracer_fallback_reasons == ()


def test_a_trace_of_measurements_is_a_measurement(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
    )
    plan = store_plan(
        compile_plan(
            spec,
            store_channel_trace(store, constant_loss_rows(80.0), work_dir),
            assets={(asset.asset_id, asset.version): asset},
        ),
        store,
    )

    manifest = run(plan, store)

    assert manifest.tracers == ("measured",)


def test_a_trace_that_mixes_measurements_with_a_model_s_fill_ins_names_both(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """A measured walk with a gap that ``FALLBACK_MODEL`` filled in: the ``fallback_model``
    samples carry no measurement, and a model may stand in for them. The scenario here ends
    before the gap, so its channel stands on measurements; the trace it binds, though, is a
    measurement in part and a model's in part, and the run names both. Recorded as an estimate
    alone, the measured part would disappear from its ``Data Origin``; as a measurement alone,
    the model's part would pass for measured."""
    asset = measured_asset()
    rows = [
        trace_row("a", "b", 0.0, path_loss_db=80.0),
        trace_row("a", "b", 1.0, sample_source="fallback_model"),
        trace_row("a", "b", 2.0, path_loss_db=80.0),
    ]
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        gap_policy=GapPolicy.FALLBACK_MODEL,
        duration_s=0.4,
    )
    plan = store_plan(
        compile_plan(
            spec,
            store_channel_trace(store, rows, work_dir),
            assets={(asset.asset_id, asset.version): asset},
        ),
        store,
    )

    manifest = run(plan, store)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert manifest.tracers == ("estimate", "measured")
    assert manifest.tracer_fallback_reasons == ()


def test_a_run_that_uses_two_tracers_names_them_both(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scenario may trace one sample by the built-in caster and another by Sionna RT: the run
    then names each, once, in a fixed order."""
    install(monkeypatch, FakeSionnaRt())

    plan = traced_link_plan(
        store,
        (GEOMETRY, GeometryPropagationMaterializer(), link_params([0.0, 1.0])),
        (SIONNA_RT, SionnaRtMaterializer(), link_params([0.5])),
    )

    manifest = run(plan, store)

    assert manifest.tracers == ("builtin_ray_caster", "sionna_rt")


# --------------------------------------------------------------------------
# A scenario that requires Sionna RT
# --------------------------------------------------------------------------


class MaterializerAskedOfNothing:
    """A ``Materializer`` that keeps the id of every plugin it is asked to compute for."""

    def __init__(self) -> None:
        self.asked_of: list[str] = []

    def resolve_or_materialize(
        self,
        plugin: Any,
        manifest: PluginManifest,
        params: Any,
        upstream_assets: Any,
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
        no_cache: bool = False,
    ) -> Any:
        self.asked_of.append(manifest.plugin_id)
        raise AssertionError("the test refuses the scenario before anything is materialized")


def requiring_sionna_rt(scenario: ScenarioSpec) -> ScenarioSpec:
    """The same scenario, saying that it requires Sionna RT."""
    return scenario.model_copy(update={"requires_sionna_rt": True})


def test_a_scenario_that_requires_sionna_rt_is_refused_on_a_host_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scenario says by ``requires_sionna_rt`` that its channel must be traced by Sionna RT. On
    a host without Sionna RT the compiler refuses it, as it refuses a scenario whose model the
    engine does not provide: with the reason, and before anything of it is materialized, so that
    no trace of it is answered by the built-in ray caster in Sionna RT's place."""
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
    materializer = MaterializerAskedOfNothing()

    with pytest.raises(CapabilityMismatchError) as refused:
        compile_scenario(
            requiring_sionna_rt(traced_link_scenario([(SIONNA_RT, link_params([0.0, 1.0]))])),
            reference_capability_manifest(),
            plugins={(SIONNA_RT.plugin_id, SIONNA_RT.version): SIONNA_RT},
            assets={("site", "1.0.0"): _site_asset()},
            materialized_plugins={(SIONNA_RT.plugin_id, SIONNA_RT.version): SionnaRtMaterializer()},
            materializer=materializer,
        )

    assert refused.value.details["reason"] == "sionna_rt_not_installed"
    assert refused.value.details["scenario_id"] == "traced-link"
    assert "requires Sionna RT" in str(refused.value)
    assert materializer.asked_of == []


def test_a_scenario_that_does_not_require_sionna_rt_is_compiled_on_a_host_without_it(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``requires_sionna_rt`` is false unless set, so a scenario written before the field existed
    still compiles where it always did, and its trace is still answered by the built-in ray
    caster where Sionna RT was asked of and is not installed."""
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
    scenario = traced_link_scenario([(SIONNA_RT, link_params([0.0, 1.0]))])

    assert scenario.requires_sionna_rt is False

    plan = traced_link_plan(store, (SIONNA_RT, SionnaRtMaterializer(), link_params([0.0, 1.0])))

    assert plan.scenario_canonical_digest == sha256_canonical(scenario)
    assert run(plan, store).tracer_fallback_reasons == ("sionna_rt_not_installed",)


def test_a_scenario_that_requires_sionna_rt_is_run_under_sionna_rt_on_a_host_that_has_it(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a host with Sionna RT the scenario compiles and runs, its channel is traced by Sionna
    RT — the adapter's own default where Sionna RT is installed — and nothing of it falls back
    to the built-in ray caster."""
    install(monkeypatch, FakeSionnaRt())

    plan = traced_link_plan(
        store,
        (SIONNA_RT, SionnaRtMaterializer(), link_params([0.0, 1.0])),
        requires_sionna_rt=True,
    )

    manifest = run(plan, store)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert manifest.tracers == ("sionna_rt",)
    assert manifest.tracer_fallback_reasons == ()


def test_a_host_that_has_sionna_rt_does_not_retrace_a_scenario_binding_the_built_in_caster(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A channel trace is computed by the tracer the scenario binds, on every host. A host with
    Sionna RT does not rewrite a binding of the built-in ray caster: the same binding that means
    one thing on one host and another elsewhere would make a run's result depend on where it
    ran. The manifest names the caster, as it does on a host without Sionna RT."""
    install(monkeypatch, FakeSionnaRt())

    plan = traced_link_plan(
        store, (GEOMETRY, GeometryPropagationMaterializer(), link_params([0.0, 1.0]))
    )

    manifest = run(plan, store)

    assert manifest.tracers == ("builtin_ray_caster",)
    assert manifest.tracer_fallback_reasons == ()


# --------------------------------------------------------------------------
# A manifest written before this reads as it did
# --------------------------------------------------------------------------


def test_a_manifest_from_before_data_origin_reads_as_it_did() -> None:
    """A run recorded without a tracer, as every run was before ADR-0016, says nothing about who
    computed its channel, and reads as it always did."""
    restored = RunManifest.model_validate(MANIFEST_BEFORE_DATA_ORIGIN)

    assert restored.tracers == ()
    assert restored.tracer_fallback_reasons == ()
    assert restored.gpu_model is None
    assert restored.cuda_version is None


def test_the_store_keeps_the_tracers_of_a_run_in_its_own_columns(
    store: SqliteArtifactStore,
) -> None:
    plan = traced_link_plan(
        store, (GEOMETRY, GeometryPropagationMaterializer(), link_params([0.0, 1.0]))
    )

    manifest = run(plan, store)

    with closing(sqlite3.connect(store.db_path)) as raw:
        columns = {row[1] for row in raw.execute("PRAGMA table_info(runs)")}
        row = raw.execute(
            "SELECT tracers, tracer_fallback_reasons FROM runs WHERE run_id=?", (manifest.run_id,)
        ).fetchone()
    assert {"tracers", "tracer_fallback_reasons"} <= columns
    assert tuple(row) == ('["builtin_ray_caster"]', "[]")
    kept = store.get_run_manifest(manifest.run_id)
    assert (kept.tracers, kept.tracer_fallback_reasons) == (("builtin_ray_caster",), ())


def _store_from_before_data_origin(tmp_path: Path, **on_host: dict[str, Any]) -> Path:
    """A data directory written before a manifest said who computed its channel: it holds one
    succeeded run made on ``on_host``, whose record has none of the fields added since, and whose
    ``runs`` table has no column for them."""
    from wsim.contracts import DB_SCHEMA_PATH
    from wsim.store.sqlite_store import DB_FILENAME

    recorded = {**MANIFEST_BEFORE_DATA_ORIGIN, **on_host}
    store_root = tmp_path / "store"
    store_root.mkdir()
    with closing(sqlite3.connect(store_root / DB_FILENAME)) as raw:
        raw.executescript(DB_SCHEMA_PATH.read_text(encoding="utf-8"))
        raw.execute(
            "INSERT INTO build_plans (build_plan_digest, scenario_id, scenario_digest,"
            " engine_cap_api, confidence_level, plan_json) VALUES (?, ?, ?, ?, ?, ?)",
            ("b" * 64, "smoke-64", "a" * 64, "1.0.0", "model_assumption", "{}"),
        )
        raw.execute(
            "INSERT INTO runs (run_id, build_plan_digest, cpu_arch, replay_mode, status,"
            " termination_reason, confidence_level, manifest_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                recorded["run_id"],
                "b" * 64,
                "darwin/arm64",
                "live_reexec",
                "succeeded",
                "completed",
                "model_assumption",
                json.dumps(recorded),
            ),
        )
        raw.commit()
        before = {row[1] for row in raw.execute("PRAGMA table_info(runs)")}
    assert not {"tracers", "tracer_fallback_reasons"} & before
    return store_root


def test_a_store_from_before_data_origin_gains_the_columns_and_keeps_its_runs(
    tmp_path: Path,
) -> None:
    """A database written before this task has no tracer columns: the store adds them when it
    opens, and a run recorded then reads as it did."""
    store_root = _store_from_before_data_origin(tmp_path)

    with SqliteArtifactStore(store_root) as store:
        with closing(sqlite3.connect(store.db_path)) as raw:
            after = {row[1] for row in raw.execute("PRAGMA table_info(runs)")}
        old = store.get_run_manifest("run-before")
    assert {"tracers", "tracer_fallback_reasons"} <= after
    assert (old.tracers, old.tracer_fallback_reasons) == ((), ())
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_run_manifest("run-before") == old


def test_a_run_recorded_before_data_origin_and_made_again_is_the_same_run(tmp_path: Path) -> None:
    """A run recorded before its manifest said who computed its channel, and made again with the
    same plan and seed, is the same computation. The record offered now carries fields the kept
    one lacks, and that is no difference; a record that differs in what the kept one says is
    still refused, as a second attempt that computed something else."""
    store_root = _store_from_before_data_origin(tmp_path)
    again = RunManifest.model_validate(MANIFEST_BEFORE_DATA_ORIGIN)

    with SqliteArtifactStore(store_root) as store:
        store.save_run_manifest(again)
        assert store.get_run_manifest("run-before").tracers == ()
        with pytest.raises(ArtifactIntegrityError) as refused:
            store.save_run_manifest(again.model_copy(update={"termination_reason": "another"}))

    assert refused.value.details["reason"] == "succeeded_run_immutable"


#: The accelerator of the image with the GPU stack, as a run's manifest names it there.
ON_THE_GPU_HOST: dict[str, Any] = {"gpu_model": "NVIDIA GeForce RTX 5090", "cuda_version": "12.8"}
#: The same run on the image without it: nothing to name.
ON_THE_PLAIN_HOST: dict[str, Any] = {"gpu_model": None, "cuda_version": None}


@pytest.mark.parametrize(
    ("recorded_on", "offered_from"),
    [
        (ON_THE_PLAIN_HOST, ON_THE_GPU_HOST),
        (ON_THE_GPU_HOST, ON_THE_PLAIN_HOST),
        (ON_THE_GPU_HOST, {"gpu_model": "NVIDIA RTX 6000 Ada Generation", "cuda_version": "13.0"}),
    ],
)
def test_a_succeeded_run_offered_again_from_a_host_with_another_gpu_is_the_same_run(
    tmp_path: Path, recorded_on: dict[str, Any], offered_from: dict[str, Any]
) -> None:
    """``gpu_model`` and ``cuda_version`` say on which machine a run was made, not what it
    computed. A succeeded run offered again from a host with another GPU or another version of
    CUDA computed the same thing: the store keeps the record it has and refuses nothing, and the
    record still names the machine of the first attempt. A difference in what the run computed is
    still refused."""
    store_root = _store_from_before_data_origin(tmp_path, **recorded_on)
    again = RunManifest.model_validate({**MANIFEST_BEFORE_DATA_ORIGIN, **offered_from})

    with SqliteArtifactStore(store_root) as store:
        store.save_run_manifest(again)
        kept = store.get_run_manifest("run-before")
        with pytest.raises(ArtifactIntegrityError) as refused:
            store.save_run_manifest(again.model_copy(update={"termination_reason": "another"}))

    assert (kept.gpu_model, kept.cuda_version) == (
        recorded_on["gpu_model"],
        recorded_on["cuda_version"],
    )
    assert refused.value.details["reason"] == "succeeded_run_immutable"


def test_the_run_manifest_schema_shows_the_new_fields_with_their_defaults() -> None:
    """The schema the console and an external tool read is made again from the model."""
    schema = json.loads(
        (Path(__file__).resolve().parents[2] / "schemas" / "run_manifest.schema.json").read_text(
            encoding="utf-8"
        )
    )

    assert schema["properties"]["tracers"]["default"] == []
    assert schema["properties"]["tracer_fallback_reasons"]["default"] == []
    assert set(schema["properties"]["tracers"]["items"]["enum"]) == {
        "sionna_rt",
        "builtin_ray_caster",
        "measured",
        "estimate",
    }
    assert schema["properties"]["tracer_fallback_reasons"]["items"] == {"type": "string"}
    assert not {"tracers", "tracer_fallback_reasons"} & set(schema["required"])
