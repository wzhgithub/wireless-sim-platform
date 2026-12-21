"""Seam S4 — ``run_experiment``: deterministic sweep expansion, concurrent runs, cache reuse.

Everything here goes through ``run_experiment`` (and ``ExperimentScheduler``) against a real
``SqliteArtifactStore`` with the reference engine and the official patch-antenna plugin.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from wsim.contracts import (
    ExperimentSpec,
    ResourceNotFoundError,
    ScenarioSpec,
    SchemaValidationError,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.scheduler import (
    EXPERIMENT_FAILED,
    EXPERIMENT_SUCCEEDED,
    ExperimentScheduler,
    RunExecutor,
    expand_sweep,
    run_experiment,
    scenario_for,
)
from wsim.store import SqliteArtifactStore

from .support import (
    CountingMaterializedPlugin,
    EngineProbe,
    ScenarioBuilder,
    lenient_plugins,
    patch_link,
    plain_link,
    release_when,
    small_marl_mesh,
    terminal_profile,
)

TX_POWER = "node_profiles.node-a.interfaces.0.tx_power_dbm"
RATE = "traffic_flows.f.model.params.rate_pps"
ANALYZER = "plugins_examples.comparison_analyzer@1.0.0"


def sweep_spec(**overrides: Any) -> ExperimentSpec:
    """A 2 × 2 sweep repeated for two seeds: eight runs of the patch-antenna link."""
    settings: dict[str, Any] = {
        "experiment_id": "sweep-8",
        "scenario": patch_link(duration_s=0.3),
        "sweep_params": {"duration_s": [0.3, 0.35], RATE: [10, 20]},
        "seed_list": (42, 43),
        "max_cpu_workers": 4,
        "gpu_worker_slots": 1,
    }
    return ExperimentSpec(**{**settings, **overrides})


# --------------------------------------------------------------------------
# Expansion
# --------------------------------------------------------------------------


def test_sweep_expands_the_cartesian_product_in_a_fixed_order() -> None:
    variants = expand_sweep(sweep_spec())

    assert [(v.index, v.seed, v.sweep_values) for v in variants] == [
        (0, 42, {"duration_s": 0.3, RATE: 10}),
        (1, 43, {"duration_s": 0.3, RATE: 10}),
        (2, 42, {"duration_s": 0.3, RATE: 20}),
        (3, 43, {"duration_s": 0.3, RATE: 20}),
        (4, 42, {"duration_s": 0.35, RATE: 10}),
        (5, 43, {"duration_s": 0.35, RATE: 10}),
        (6, 42, {"duration_s": 0.35, RATE: 20}),
        (7, 43, {"duration_s": 0.35, RATE: 20}),
    ]
    # Parameters sort by path, seeds keep the order listed, and the expansion is a pure function.
    assert [v.variant_id for v in variants] == [f"sweep-8#v{index:04d}" for index in range(8)]
    assert expand_sweep(sweep_spec()) == variants


def test_a_variant_is_exactly_the_scenario_an_author_would_have_written_for_that_point() -> None:
    spec = sweep_spec()
    (variant,) = [v for v in expand_sweep(spec) if v.index == 6]

    swept = scenario_for(spec.scenario, variant)
    flow = spec.scenario.traffic_flows["f"]
    hand_written = spec.scenario.model_copy(
        update={
            "duration_s": 0.35,
            "base_seed": 42,
            "traffic_flows": {
                "f": flow.model_copy(
                    update={"model": flow.model.model_copy(update={"params": {"rate_pps": 20}})}
                )
            },
        }
    )

    assert sha256_canonical(swept) == sha256_canonical(hand_written)
    assert swept.base_seed == 42 and swept.duration_s == 0.35
    # The base scenario itself is never modified.
    assert spec.scenario.duration_s == 0.3 and spec.scenario.traffic_flows["f"].model.params == {
        "rate_pps": 10.0
    }


def test_dotted_paths_reach_list_items_new_mapping_keys_and_ids_that_contain_a_dot() -> None:
    builder = ScenarioBuilder("paths", duration_s=0.2).with_profiles(terminal_profile())
    builder.with_node("relay.1", "terminal", (0.0, 0.0, 1.5))
    builder.with_node("peer", "terminal", (60.0, 0.0, 1.5))
    builder.with_link("relay.1", "peer")
    builder.with_flow("f", "relay.1", "peer")
    spec = ExperimentSpec(
        experiment_id="paths",
        scenario=builder.build(),
        sweep_params={
            "nodes.relay.1.position_m.0": [0.0, 15.0],  # a key with a dot, then a list index
            "environment.propagation.params.reference_distance_m": [1.0, 10.0],  # a new key
        },
        seed_list=(7,),
    )

    moved = scenario_for(spec.scenario, expand_sweep(spec)[3])

    assert moved.nodes["relay.1"].position_m == (15.0, 0.0, 1.5)
    assert moved.nodes["relay.1"].node_id == "relay.1" and "relay" not in moved.nodes
    assert moved.environment.propagation.params == {"exponent": 3.0, "reference_distance_m": 10.0}
    assert moved.base_seed == 7


@pytest.mark.parametrize(
    ("sweep_params", "seed_list", "reason"),
    [
        ({"no.such.member": [1]}, (42,), "unknown_path"),
        ({"duration_s.extra": [1.0]}, (42,), "path_enters_a_value"),
        ({"nodes.a.position_m.5": [1.0]}, (42,), "index_out_of_range"),
        ({"traffic_flows.noflow.model": [1]}, (42,), "unknown_path"),
        ({"base_seed": [43]}, (42,), "reserved_path"),
        ({"duration_s": []}, (42,), "empty_sweep_values"),
        ({"duration_s": [0.5, 0.5]}, (42,), "duplicate_sweep_values"),
        ({"duration_s": ["half a second"]}, (42,), "invalid_sweep_value"),
        ({}, (), "empty_seed_list"),
        ({}, (42, 42), "duplicate_seed"),
        ({"nodes..a": [1]}, (42,), "malformed_path"),
        ({"duration_s.x": [1.0]}, (42,), "path_enters_a_value"),
        ({"nodes.a.position_m.x": [1.0]}, (42,), "unknown_path"),
    ],
)
def test_an_invalid_sweep_is_refused_before_any_compute(
    sweep_params: dict[str, list[Any]], seed_list: tuple[int, ...], reason: str
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        expand_sweep(sweep_spec(sweep_params=sweep_params, seed_list=seed_list))

    assert refused.value.details["reason"] == reason
    assert refused.value.http_status == 400


# --------------------------------------------------------------------------
# Eight runs, four workers, one materialization per input
# --------------------------------------------------------------------------


def test_eight_runs_share_one_materialization_per_input_and_hit_the_cache_on_repeats(
    store: SqliteArtifactStore,
) -> None:
    counting = CountingMaterializedPlugin()
    probe = EngineProbe()
    plugins = lenient_plugins(materialized=counting)
    spec = sweep_spec()

    released = release_when(probe, 4)
    first = run_experiment(spec, store, executor=RunExecutor(plugins=plugins, engine_factory=probe))

    assert released.is_set() and probe.snapshot() == {"started": 8, "running": 0, "peak_running": 4}
    assert first.status == EXPERIMENT_SUCCEEDED and (first.succeeded, first.failed) == (8, 0)
    # The seed is part of a materialization input: one computation per seed, never per run, even
    # though four workers compiled the same inputs at the same instant.
    assert counting.calls == 2
    assert (first.materialization_cache_hits, first.materialization_cache_misses) == (6, 2)
    for seed in spec.seed_list:
        of_seed = [v for v in first.variants if v.seed == seed]
        assert [v.materialization_cache_hits for v in of_seed].count(1) == 3
        assert [v.materialization_cache_hits for v in of_seed].count(0) == 1
    assert all(v.materialized_ir_count == 1 for v in first.variants)
    assert first.gpu_pool_stats is not None
    assert first.gpu_pool_stats.max_slots == 1 and first.gpu_pool_stats.peak_concurrent_slots == 0
    # Everything the experiment produced is in the authoritative store.
    assert store.get_experiment("sweep-8") == (spec, EXPERIMENT_SUCCEEDED)
    assert len(store.list_runs("sweep-8")) == 8
    for variant in first.variants:
        assert variant.run_id is not None
        manifest = store.get_run_manifest(variant.run_id)
        assert manifest.experiment_id == "sweep-8" and manifest.base_seed == variant.seed
        assert manifest.scenario_id == "patch-link"
        assert manifest.artifact_checksums == variant.artifact_checksums
        assert variant.metrics_summary == manifest.metrics_summary
        # Every run was analysed; without a baseline the report describes the run alone.
        report = variant.analysis_reports[ANALYZER]
        assert report["schema"] == "wsim.analysis.comparison/1"
        assert report["comparison"] is None and report["run_id"] == variant.run_id

    # Repeating the experiment recomputes nothing: every materialization is a cache hit, and the
    # same experiment addresses the same eight run records.
    again = run_experiment(spec, store, executor=RunExecutor(plugins=plugins, engine_factory=probe))
    assert counting.calls == 2
    assert (again.materialization_cache_hits, again.materialization_cache_misses) == (8, 0)
    assert again.run_ids == first.run_ids
    assert all(v.materialization_cache_hits == 1 for v in again.variants)
    assert len(store.list_runs("sweep-8")) == 8


def test_run_ids_and_traces_do_not_depend_on_how_many_workers_ran_them(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(experiment_id="workers", seed_list=(42,), max_cpu_workers=1)
    alone = run_experiment(spec, store)
    together = run_experiment(
        spec.model_copy(update={"experiment_id": "workers", "max_cpu_workers": 8}), store
    )

    assert alone.run_ids == together.run_ids
    assert [v.artifact_checksums for v in alone.variants] == [
        v.artifact_checksums for v in together.variants
    ]
    assert [v.metrics_summary for v in alone.variants] == [
        v.metrics_summary for v in together.variants
    ]


def test_a_sweep_point_the_scenario_rejects_fails_alone_and_the_others_still_run(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(
        experiment_id="bad-point",
        sweep_params={"environment.propagation.params.exponent": [3.0, "three"]},
        seed_list=(42,),
    )

    report = run_experiment(spec, store)

    assert report.status == EXPERIMENT_FAILED and (report.succeeded, report.failed) == (1, 1)
    good, bad = report.variants
    assert good.status == EXPERIMENT_SUCCEEDED and good.run_id is not None
    assert bad.status == EXPERIMENT_FAILED and bad.run_id is None and bad.build_plan_digest is None
    assert bad.error is not None and bad.error.error_code == SchemaValidationError.error_code
    assert bad.sweep_values["environment.propagation.params.exponent"] == "three"
    assert store.get_experiment("bad-point") == (spec, EXPERIMENT_FAILED)
    assert store.list_runs("bad-point") and all(
        r.runner_state.value == "succeeded" for r in store.list_runs("bad-point")
    )


def test_when_no_run_succeeds_the_first_error_is_raised_and_the_experiment_is_recorded_failed(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(experiment_id="all-bad", seed_list=(42,), sweep_params={RATE: [None]})

    with pytest.raises(SchemaValidationError, match="rate_pps None is not of type"):
        run_experiment(spec, store)

    assert store.get_experiment("all-bad") == (spec, EXPERIMENT_FAILED)
    assert store.list_runs("all-bad") == []


# --------------------------------------------------------------------------
# Baseline comparison
# --------------------------------------------------------------------------


def test_every_variant_is_compared_with_the_baseline_run_the_experiment_names(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    def at_power(dbm: float) -> ScenarioSpec:
        spec = plain_link(duration_s=0.5)
        first = spec.node_profiles["node-a"]
        return spec.model_copy(
            update={
                "node_profiles": {
                    **spec.node_profiles,
                    "node-a": first.model_copy(
                        update={
                            "interfaces": (
                                first.interfaces[0].model_copy(update={"tx_power_dbm": dbm}),
                            )
                        }
                    ),
                }
            }
        )

    quiet = executor.run_scenario(at_power(0.0), store)  # 0 dBm does not reach 60 m
    assert quiet.metrics_summary.e2e_delivery_ratio == 0.0
    spec = ExperimentSpec(
        experiment_id="power-sweep",
        scenario=at_power(0.0),
        sweep_params={TX_POWER: [0.0, 10.0, 20.0]},
        seed_list=(42,),
        baseline_run_id=quiet.run_id,
    )

    report = run_experiment(spec, store, executor=executor)

    assert report.baseline_run_id == quiet.run_id and report.status == EXPERIMENT_SUCCEEDED
    comparisons = [v.analysis_reports[ANALYZER]["comparison"] for v in report.variants]
    assert [c["verdict"] for c in comparisons] == ["unchanged", "improved", "improved"]
    assert comparisons[0]["delivery_ratio_delta"] == 0.0
    assert comparisons[2]["delivery_ratio_delta"] == pytest.approx(1.0)
    assert comparisons[2]["packets_delivered_delta"] == 5
    assert comparisons[2]["mean_sinr_db_delta"] == pytest.approx(20.0)
    for variant in report.variants:
        baseline = variant.analysis_reports[ANALYZER]["baseline"]
        assert baseline["run_id"] == quiet.run_id
        assert baseline["metrics"]["delivery_ratio"] == 0.0


def test_an_unknown_baseline_run_is_not_found_before_any_compute(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(experiment_id="no-baseline", baseline_run_id="run-nowhere")

    with pytest.raises(ResourceNotFoundError, match="run-nowhere"):
        run_experiment(spec, store)

    assert store.list_experiments() == [] and store.list_runs() == []


# --------------------------------------------------------------------------
# Worker processes
# --------------------------------------------------------------------------


def test_process_workers_produce_the_same_runs_as_threads_and_open_their_own_store_connection(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(experiment_id="processes", max_cpu_workers=2)
    plugins = lenient_plugins()

    on_threads = ExperimentScheduler(executor=RunExecutor(plugins=plugins)).run(spec, store)
    on_processes = ExperimentScheduler(
        executor=RunExecutor(plugins=plugins), worker_model="process"
    ).run(spec.model_copy(update={"experiment_id": "processes-2"}), store)

    assert on_processes.status == EXPERIMENT_SUCCEEDED
    assert on_processes.run_ids is not None and len(on_processes.run_ids) == 8
    assert [v.artifact_checksums for v in on_processes.variants] == [
        v.artifact_checksums for v in on_threads.variants
    ]
    assert [v.metrics_summary for v in on_processes.variants] == [
        v.metrics_summary for v in on_threads.variants
    ]
    # The cache lives in the store, so the processes reused what the threads had computed.
    assert (on_processes.materialization_cache_hits, on_processes.materialization_cache_misses) == (
        8,
        0,
    )
    assert len(store.list_runs("processes")) == 8 and len(store.list_runs("processes-2")) == 8


def test_process_workers_refuse_a_plan_that_needs_the_shared_inference_pool(
    store: SqliteArtifactStore,
) -> None:
    """A pool lives in one process; rather than fall back on every tick, the run is refused."""
    spec = ExperimentSpec(experiment_id="pool-on-processes", scenario=small_marl_mesh())

    with pytest.raises(SemanticValidationError) as refused:
        ExperimentScheduler(worker_model="process").run(spec, store)

    assert refused.value.details["reason"] == "shared_gpu_pool_needs_thread_workers"
    assert refused.value.details["plugins"] == ["plugins_examples.per_target_marl_power@1.0.0"]
    assert store.list_runs("pool-on-processes") == []


def test_a_pool_cannot_be_shared_with_process_workers(store: SqliteArtifactStore) -> None:
    from wsim.gpu_pool import SharedGpuInferencePool

    pool = SharedGpuInferencePool(max_slots=1)
    try:
        with pytest.raises(ValueError, match="cannot be shared with process workers"):
            ExperimentScheduler(worker_model="process").run(sweep_spec(), store, gpu_pool=pool)
    finally:
        pool.close()


def test_the_default_host_runs_the_official_plugins_without_any_configuration(
    store: SqliteArtifactStore,
) -> None:
    report = run_experiment(
        ExperimentSpec(
            experiment_id="defaults", scenario=patch_link(), seed_list=(42, 43), max_cpu_workers=2
        ),
        store,
    )

    assert report.status == EXPERIMENT_SUCCEEDED and report.succeeded == 2
    assert report.materialization_cache_misses == 2 and report.materialization_cache_hits == 0


def test_the_report_summary_is_plain_json_data_that_names_every_run(
    store: SqliteArtifactStore,
) -> None:
    spec = sweep_spec(experiment_id="summary", seed_list=(42,), sweep_params={RATE: [10, 20]})
    report = run_experiment(spec, store)

    summary = report.summary()
    first = report.variants[0]
    assert first.run_id is not None

    # Nothing a job could not store, and nothing bulky: the report itself is one request away.
    assert json.loads(json.dumps(summary)) == summary
    assert summary["experiment_id"] == "summary" and summary["status"] == EXPERIMENT_SUCCEEDED
    assert (summary["run_count"], summary["succeeded"], summary["failed"]) == (2, 2, 0)
    assert summary["variants"][0]["run_id"] == first.run_id
    assert summary["variants"][0]["metrics"] == store.get_run_manifest(
        first.run_id
    ).metrics_summary.model_dump(mode="json")
    assert summary["variants"][0]["comparison"] is None  # no baseline was named
    assert "analysis_reports" not in summary["variants"][0]  # the bulk stays out of a job status
