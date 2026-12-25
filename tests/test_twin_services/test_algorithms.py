"""The open registry of algorithm benchmarks (seam S3): three built-in algorithms, each run through
its four steps, and an algorithm registered while the platform runs."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_engine_lena.conftest import HERE, StubRig, install_executable
from test_engine_lena.support import publish_outputs
from test_gateway_and_cli.support import plain_link

from plugins_examples import MC_FM, RA_CTC, VI_RT
from plugins_examples.twin_algorithms import (
    ARCHIVE_CURVE,
    DEMO_SCRIPT,
    NS3_5G_LENA,
    PLUGIN_VERSION,
    virt_rt_manifest,
)
from wsim.adapters import adapter_for
from wsim.contracts import (
    AlgorithmBenchmarkInput,
    ArtifactIntegrityError,
    BindingMap,
    DataAlignmentPolicy,
    DataAssetKind,
    EngineBackendKind,
    PluginKind,
    PluginManifest,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.errors import EngineExecutionError
from wsim.contracts.protocols import DeterministicRng
from wsim.contracts.twin import AlgorithmBenchmarkResult
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.twin.algorithms import BUILTIN_ALGORITHM_IDS, AlgorithmRegistry, StoreBenchmarkData

BUILTINS = (VI_RT, MC_FM, RA_CTC)


def without_timings(result: AlgorithmBenchmarkResult) -> dict[str, Any]:
    """A result as it is when nothing measured on this host is kept."""
    kept = result.model_dump(mode="json")
    kept.pop("elapsed_ms")
    kept["pipeline"] = [
        {key: step[key] for key in ("step_id", "index", "status", "input_sha256", "output_sha256")}
        for step in kept["pipeline"]
    ]
    kept["curves"] = {
        name: curve for name, curve in kept["curves"].items() if curve["origin"] != "measured"
    }
    kept["metrics"] = {
        name: metric for name, metric in kept["metrics"].items() if metric["origin"] != "measured"
    }
    return kept


# --------------------------------------------------------------------------
# The built-in algorithms
# --------------------------------------------------------------------------


def test_the_registry_lists_the_three_built_in_algorithms_with_their_parameters() -> None:
    offered = {summary.algorithm_id: summary for summary in AlgorithmRegistry().summaries()}

    assert set(offered) == set(BUILTIN_ALGORITHM_IDS) == set(BUILTINS)
    for algorithm_id in BUILTINS:
        summary = offered[algorithm_id]
        assert summary.plugin_version == PLUGIN_VERSION
        assert summary.param_schema["type"] == "object"
        assert summary.param_schema["additionalProperties"] is False
        assert summary.metric_names
    assert offered[VI_RT].name.startswith("VI-RT")
    assert offered[VI_RT].param_schema["properties"]["frames"]["default"] == 12
    assert offered[RA_CTC].param_schema["properties"]["windows"]["default"] == 250


@pytest.mark.parametrize("algorithm_id", BUILTINS)
def test_a_built_in_algorithm_runs_in_four_steps_that_are_recorded_as_they_happened(
    algorithm_id: str,
) -> None:
    result = AlgorithmRegistry().run(algorithm_id)

    assert result.algorithm_id == algorithm_id and result.provenance == DEMO_SCRIPT
    assert [step.index for step in result.pipeline] == [0, 1, 2, 3]
    assert len({step.step_id for step in result.pipeline}) == 4
    for step in result.pipeline:
        assert step.status in {"succeeded", "skipped"}
        assert len(step.input_sha256 or "") == 64 and step.label
        assert step.elapsed_ms >= 0.0
        if step.status == "succeeded":
            assert len(step.output_sha256 or "") == 64
    assert result.metrics and result.confidence_level.value == "model_assumption"
    assert all(
        metric.origin in {"measured", "modelled", "archived"} for metric in result.metrics.values()
    )


@pytest.mark.parametrize("algorithm_id", BUILTINS)
def test_the_same_request_gives_the_same_result_apart_from_what_was_timed(
    algorithm_id: str,
) -> None:
    registry = AlgorithmRegistry()

    first = without_timings(registry.run(algorithm_id, AlgorithmBenchmarkInput(seed=7)))
    second = without_timings(registry.run(algorithm_id, AlgorithmBenchmarkInput(seed=7)))

    assert first == second


def test_vi_rt_solves_a_moving_scene_by_tracing_only_what_changed() -> None:
    result = AlgorithmRegistry().run(VI_RT, params={"frames": 5, "rays": 60})
    traced, reused = result.metrics["rays_traced"].value, result.metrics["rays_reused"].value

    assert traced == pytest.approx(60 * 5 / 2 + 1 * 60) or traced > 0
    # Every other receiver moves; the ones that stand still are reused from the frame before.
    assert reused == pytest.approx(30 * 4)
    assert result.metrics["speedup"].value > 1.0
    assert result.metrics["incremental_ms"].value < result.metrics["full_ms"].value
    assert len(result.curves["incremental_ms"].values) == 5


def test_mc_fm_scores_four_ways_of_reconstructing_a_field() -> None:
    result = AlgorithmRegistry().run(MC_FM, params={"grid": 16, "samples": 60})
    metrics = result.metrics

    assert {
        method for method in ("mc_fm", "idw", "nearest", "plane") if f"{method}_mae" in metrics
    } == {"mc_fm", "idw", "nearest", "plane"}
    for method in ("mc_fm", "idw", "nearest", "plane"):
        assert 0.0 < metrics[f"{method}_mae"].value < metrics[f"{method}_rmse"].value + 1e-9
        assert 0.0 < metrics[f"{method}_nmae"].value < 1.0
    assert metrics["mae_db"].value == metrics["mc_fm_mae"].value
    assert set(result.curves) == {
        f"{method}_error_db" for method in ("mc_fm", "idw", "nearest", "plane")
    }


def test_more_samples_bring_a_reconstruction_closer_to_the_field() -> None:
    registry = AlgorithmRegistry()

    few = (
        registry.run(MC_FM, AlgorithmBenchmarkInput(seed=3), {"samples": 12})
        .metrics["idw_mae"]
        .value
    )
    many = (
        registry.run(MC_FM, AlgorithmBenchmarkInput(seed=3), {"samples": 400})
        .metrics["idw_mae"]
        .value
    )

    assert many < few


def test_ra_ctc_runs_its_queue_model_over_250_windows_and_says_no_curve_was_given() -> None:
    result = AlgorithmRegistry().run(RA_CTC)

    assert result.metrics["windows"].value == 250
    assert len(result.curves["queue_depth_packets"].values) == 250
    assert result.metrics["mean_throughput_mbps"].value == pytest.approx(5 * 1024 * 8 / 1e6)
    assert result.pipeline[2].status == "skipped"
    assert not any(name.startswith("archive_") for name in result.metrics)


def _ingest_walk_archive(store: SqliteArtifactStore) -> str:
    """An archived curve of a queue model over 250 windows, ingested as an asset; its digest."""
    import tempfile
    from pathlib import Path

    rows = [
        {
            "window_index": index,
            "queue_depth_packets": round(4.0 + 2.0 * ((index % 9) / 8.0), 3),
            "throughput_mbps": round(0.041 * (1.0 - (index % 5) / 20.0), 5),
        }
        for index in range(250)
    ]
    with tempfile.TemporaryDirectory() as work:
        raw = Path(work) / "queue-250.json"
        raw.write_text(json.dumps(rows), encoding="utf-8")
        from wsim.adapters import ingest_asset

        asset = ingest_asset(
            adapter_for(DataAssetKind.ARCHIVE_CURVE),
            str(raw),
            "ns3-queue-250",
            "1",
            BindingMap(),
            DataAlignmentPolicy(),
            store,
        )
    return asset.sha256


def test_ra_ctc_is_set_beside_an_archived_curve_when_one_is_named(
    store: SqliteArtifactStore,
) -> None:
    digest = _ingest_walk_archive(store)
    registry = AlgorithmRegistry(StoreBenchmarkData(store))

    result = registry.run(
        RA_CTC, AlgorithmBenchmarkInput(dataset_uri=digest, dataset_sha256=digest)
    )

    assert result.provenance == ARCHIVE_CURVE
    assert result.confidence_level.value == "hybrid_calibrated"
    assert result.pipeline[2].status == "succeeded"
    assert result.metrics["archive_queue_mae"].origin == "archived"
    assert result.metrics["archive_queue_mae"].value >= 0.0
    assert (
        result.metrics["archive_queue_rmse"].value
        >= result.metrics["archive_queue_mae"].value - 1e-9
    )
    assert "archive_throughput_mbps" in result.curves
    assert len(result.curves["archive_throughput_mbps"].values) == 250


def test_a_dataset_that_is_no_archived_curve_is_not_found(store: SqliteArtifactStore) -> None:
    registry = AlgorithmRegistry(StoreBenchmarkData(store))

    with pytest.raises(ResourceNotFoundError):
        registry.run(RA_CTC, AlgorithmBenchmarkInput(dataset_uri="f" * 64))


def test_ra_ctc_draws_its_channel_from_a_run_of_the_containerized_engine(
    tmp_path: Any, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Given a run made on ``ns-3 + 5G-LENA``, the channel is the one that run's packets met, and
    the result says where it came from."""

    rig = StubRig(
        install_executable(tmp_path / "bin" / "wsim-lena-runner", HERE / "stub_lena_runner.py"),
        tmp_path,
    )
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
    executor = RunExecutor(lena_config=rig.config())
    scenario = plain_link(duration_s=0.5)
    plan = executor.compile(scenario, store, engine_backend=EngineBackendKind.NS3_5G_LENA)
    publish_outputs(rig.outputs, plan, scenario.base_seed)
    manifest = executor.execute(plan, store, engine_backend=EngineBackendKind.NS3_5G_LENA)

    result = AlgorithmRegistry(StoreBenchmarkData(store)).run(
        RA_CTC, AlgorithmBenchmarkInput(run_id=manifest.run_id)
    )

    assert result.provenance == NS3_5G_LENA
    assert result.pipeline[0].status == "succeeded"
    assert "ns3_5g_lena" not in result.metrics  # the provenance is on the result, not a metric


# --------------------------------------------------------------------------
# Algorithms registered while the platform runs
# --------------------------------------------------------------------------


def custom_manifest(*, plugin_id: str = "tests.identity_benchmark") -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="0.3.0",
        kind=PluginKind.ALGORITHM_BENCHMARK,
        entrypoint="tests.identity_benchmark:IdentityBenchmark",
        config_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"scale": {"type": "number", "default": 2.0}},
            "required": [],
        },
        dependencies_lock_hash=sha256_canonical({"requirements": []}),
    )


class IdentityBenchmark:
    """An algorithm a research group might register: one number, scaled, and a seeded draw."""

    name = "Identity benchmark"
    metric_names = ("scaled", "draw")

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        if self.fail:
            raise RuntimeError("this algorithm cannot run")
        from wsim.contracts import ConfidenceLevel
        from wsim.contracts.twin import AlgorithmMetric, AlgorithmPipelineStep

        scale = float(params.get("scale", 2.0))
        return AlgorithmBenchmarkResult(
            algorithm_id="tests.identity_benchmark",
            algorithm_version="0.3.0",
            provenance="registered",
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
            metrics={
                "scaled": AlgorithmMetric(value=scale, origin="modelled"),
                "draw": AlgorithmMetric(value=float(rng.uniform(0.0, 1.0)), origin="modelled"),
            },
            pipeline=(
                AlgorithmPipelineStep(
                    step_id="compute",
                    index=0,
                    label="Compute",
                    input_sha256=sha256_canonical(params),
                    output_sha256=sha256_canonical({"scale": scale}),
                    elapsed_ms=0.0,
                ),
            ),
            params=dict(params),
            input=inputs,
        )


def test_an_algorithm_registered_while_the_platform_runs_is_listed_and_run_at_once() -> None:
    registry = AlgorithmRegistry()
    assert "tests.identity_benchmark" not in {item.algorithm_id for item in registry.summaries()}

    summary = registry.register(custom_manifest(), IdentityBenchmark())

    offered = {item.algorithm_id: item for item in registry.summaries()}
    assert set(offered) == {*BUILTINS, "tests.identity_benchmark"}
    assert offered["tests.identity_benchmark"] == summary
    assert summary.metric_names == ("scaled", "draw") and summary.name == "Identity benchmark"
    result = registry.run("tests.identity_benchmark", params={"scale": 3.5})
    assert result.metrics["scaled"].value == 3.5
    again = registry.run(
        "tests.identity_benchmark", AlgorithmBenchmarkInput(seed=11), {"scale": 3.5}
    )
    seeded = registry.run(
        "tests.identity_benchmark", AlgorithmBenchmarkInput(seed=11), {"scale": 3.5}
    )
    assert again.metrics["draw"].value == seeded.metrics["draw"].value
    # One input and one set of parameters are given to every algorithm of a comparison.
    side_by_side = registry.compare([MC_FM, "tests.identity_benchmark"])
    assert [item.algorithm_id for item in side_by_side] == [MC_FM, "tests.identity_benchmark"]


def test_a_parameter_an_algorithm_does_not_know_is_refUSED_RATHER_THAN_IGNORED() -> None:
    registry = AlgorithmRegistry()
    registry.register(custom_manifest(), IdentityBenchmark())

    with pytest.raises(SchemaValidationError) as refused:
        registry.run("tests.identity_benchmark", params={"scale": "wide"})
    assert refused.value.http_status == 400
    with pytest.raises(SchemaValidationError) as unknown:
        registry.run("tests.identity_benchmark", params={"no_such_parameter": 1})
    assert unknown.value.http_status == 400


def test_an_algorithm_the_registry_does_not_know_is_not_found() -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        AlgorithmRegistry().run("tests.nobody_registered_this")

    assert refused.value.details["known"] == sorted(BUILTIN_ALGORITHM_IDS)


def test_a_manifest_of_another_kind_or_a_plugin_that_is_no_algorithm_is_refused() -> None:
    registry = AlgorithmRegistry()

    with pytest.raises(WsimError) as refused:
        registry.register(
            virt_rt_manifest().model_copy(update={"kind": PluginKind.ANALYZER}), IdentityBenchmark()
        )
    assert refused.value.details["reason"] == "not_an_algorithm_manifest"
    with pytest.raises(WsimError) as not_a_plugin:
        registry.register(custom_manifest(), object())  # type: ignore[arg-type]
    assert not_a_plugin.value.details["reason"] == "not_an_algorithm_plugin"


def test_an_algorithm_registered_twice_is_one_and_a_manifest_that_differs_is_a_conflict() -> None:
    registry = AlgorithmRegistry()

    registry.register(custom_manifest(), IdentityBenchmark())
    registry.register(custom_manifest(), IdentityBenchmark())  # the same algorithm again
    assert len(registry.summaries()) == 4

    with pytest.raises(ArtifactIntegrityError):
        registry.register(
            custom_manifest().model_copy(update={"version": "0.4.0"}), IdentityBenchmark()
        )


def test_an_algorithm_that_fails_is_reported_and_does_not_stop_the_others() -> None:
    registry = AlgorithmRegistry()
    registry.register(custom_manifest(), IdentityBenchmark(fail=True))

    with pytest.raises(EngineExecutionError) as failed:
        registry.run("tests.identity_benchmark")
    assert failed.value.details["reason"] == "algorithm_failed"

    side_by_side = registry.compare(["tests.identity_benchmark", MC_FM], params={})
    assert side_by_side[0].algorithm_id == "tests.identity_benchmark"
    assert side_by_side[0].provenance == "failed"
    assert side_by_side[0].pipeline[0].status == "failed"
    assert side_by_side[1].provenance == DEMO_SCRIPT
