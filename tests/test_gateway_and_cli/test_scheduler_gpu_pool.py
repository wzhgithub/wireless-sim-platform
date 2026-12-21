"""Seam S4 — the bounded ``SharedGpuInferencePool`` under a multi-Runner experiment.

Six Runners execute at once, each driving a ``per_target`` policy in ``shared_gpu_pool`` isolation.
They all submit to one pool of two slots, and nothing may exceed that bound, corrupt another run,
or change what a run computes.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from plugins_examples.control_policies import PerTargetMarlPowerPolicy
from wsim.contracts import ExperimentSpec, ResourceNotFoundError
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.scheduler import (
    EXPERIMENT_SUCCEEDED,
    ExperimentReport,
    RunExecutor,
    run_experiment,
)
from wsim.store import SqliteArtifactStore

from .support import (
    MARL,
    EngineProbe,
    holding_policy_factory,
    lenient_plugins,
    release_when,
    small_marl_mesh,
)

SEEDS = (1, 2, 3, 4, 5, 6)
#: Decision instants of a 0.45 s run under a 200 ms trigger: t = 0.0, 0.2, 0.4.
DECISIONS_PER_RUN = 3


def pool_spec(experiment_id: str, *, slots: int, seeds: tuple[int, ...] = SEEDS) -> ExperimentSpec:
    return ExperimentSpec(
        experiment_id=experiment_id,
        scenario=small_marl_mesh(),
        seed_list=seeds,
        max_cpu_workers=6,
        gpu_worker_slots=slots,
    )


def by_seed(report: ExperimentReport) -> dict[int, Any]:
    return {variant.seed: variant for variant in report.variants}


# --------------------------------------------------------------------------
# The bound
# --------------------------------------------------------------------------


@pytest.mark.parametrize("slots", [1, 2])
def test_six_runners_share_the_pool_without_exceeding_its_slots(
    store: SqliteArtifactStore, slots: int
) -> None:
    seen: dict[str, Any] = {"active": 0, "peak": 0, "batches": 0}
    probe = EngineProbe()
    plugins = lenient_plugins(policy=holding_policy_factory(hold_s=0.02, shared=seen))

    released = release_when(probe, 6)
    report = run_experiment(
        pool_spec(f"pool-{slots}", slots=slots),
        store,
        executor=RunExecutor(plugins=plugins, engine_factory=probe),
    )

    # All six runners really were in flight together.
    assert released.is_set() and probe.snapshot()["peak_running"] == 6
    assert report.status == EXPERIMENT_SUCCEEDED and report.succeeded == len(SEEDS)
    stats = report.gpu_pool_stats
    assert stats is not None
    # The pool served every batch of every run, and never more at once than it has slots — as the
    # policy itself counted, not only the pool's own ledger.
    assert stats.max_slots == slots
    assert 1 <= stats.peak_concurrent_slots <= slots
    assert stats.active_slots == 0
    assert stats.total_batches_served == len(SEEDS) * DECISIONS_PER_RUN
    assert seen["peak"] <= slots and seen["active"] == 0
    assert seen["batches"] == stats.total_batches_served
    for variant in report.variants:
        assert variant.metrics_summary is not None
        # No batch was lost to a timeout or a race: every decision was the policy's own.
        assert variant.metrics_summary.control_decisions_count == DECISIONS_PER_RUN
        assert variant.metrics_summary.control_fallback_count == 0


def test_runs_under_the_shared_pool_match_the_same_seeds_executed_one_at_a_time(
    store: SqliteArtifactStore,
) -> None:
    seen: dict[str, Any] = {"active": 0, "peak": 0, "batches": 0}
    executor = RunExecutor(plugins=lenient_plugins(policy=holding_policy_factory(0.01, seen)))

    together = run_experiment(pool_spec("together", slots=2), store, executor=executor)
    alone = {
        seed: run_experiment(
            pool_spec(f"alone-{seed}", slots=1, seeds=(seed,)), store, executor=executor
        )
        for seed in SEEDS
    }

    assert together.status == EXPERIMENT_SUCCEEDED
    for seed, report in alone.items():
        assert report.status == EXPERIMENT_SUCCEEDED
        (single,) = report.variants
        shared = by_seed(together)[seed]
        assert single.run_id is not None and shared.run_id is not None
        assert single.metrics_summary == shared.metrics_summary
        assert single.artifact_checksums == shared.artifact_checksums
        # The seed, not the slot or the company, decides what a run computes.
        assert store.get_run_manifest(single.run_id).base_seed == seed


def test_the_pool_is_closed_when_the_scheduler_owns_it_and_left_open_when_it_is_supplied(
    store: SqliteArtifactStore,
) -> None:
    supplied = SharedGpuInferencePool(max_slots=1, policies={MARL: PerTargetMarlPowerPolicy})
    try:
        on_supplied = run_experiment(
            pool_spec("supplied", slots=2, seeds=(1,)), store, gpu_pool=supplied
        )
        still_open = supplied.health().ready  # a supplied pool belongs to whoever supplied it
    finally:
        supplied.close()
    owned = run_experiment(pool_spec("owned", slots=1, seeds=(1,)), store)

    # The experiment's own request (two slots) did not widen the supplied one-slot pool.
    assert on_supplied.gpu_pool_stats is not None and on_supplied.gpu_pool_stats.max_slots == 1
    assert on_supplied.gpu_pool_stats.total_batches_served == DECISIONS_PER_RUN
    assert still_open
    assert owned.gpu_pool_stats is not None and owned.gpu_pool_stats.max_slots == 1


def test_a_shared_gpu_pool_policy_the_pool_cannot_serve_is_refused_before_any_engine_starts(
    store: SqliteArtifactStore,
) -> None:
    """Otherwise every tick would be answered by a fallback: a run that was never controlled."""
    plugins = replace(
        lenient_plugins(),
        pool_policies={
            key: factory for key, factory in lenient_plugins().pool_policies.items() if key != MARL
        },
    )

    with pytest.raises(ResourceNotFoundError) as refused:
        run_experiment(
            pool_spec("unserved", slots=1, seeds=(1,)),
            store,
            executor=RunExecutor(plugins=plugins),
        )

    assert refused.value.details["reason"] == "policy_not_registered"
    assert refused.value.details["plugins"] == ["plugins_examples.per_target_marl_power@1.0.0"]
    assert store.list_runs("unserved") == []


def test_an_experiment_without_control_never_uses_the_pool(store: SqliteArtifactStore) -> None:
    from .support import patch_link

    report = run_experiment(
        ExperimentSpec(
            experiment_id="no-control", scenario=patch_link(), seed_list=(1, 2), gpu_worker_slots=3
        ),
        store,
    )

    assert report.gpu_pool_stats is not None
    assert report.gpu_pool_stats.total_batches_served == 0
    assert report.gpu_pool_stats.peak_concurrent_slots == 0
