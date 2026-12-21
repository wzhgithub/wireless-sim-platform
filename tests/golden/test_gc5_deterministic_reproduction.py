"""GC-5 — Level 1 deterministic reproduction from the ``RunManifest``.

The same inputs give the same run: the same ``run_id``, the same metrics and the same trace bytes,
whether a run is repeated, reproduced from its recorded decisions, executed live again, or executed
as one run of a sweep beside others on a shared GPU inference pool.
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from wsim.cli.main import app
from wsim.contracts import ExperimentSpec, JobKind, JobStatus, ReplayMode, RunManifest
from wsim.gateway import GatewayClient
from wsim.scheduler import RunExecutor, run_experiment
from wsim.store import SqliteArtifactStore

from .support import (
    control_log,
    jammed_link_builder,
    lenient_hop,
    lenient_sensing,
    small_marl_mesh,
    victims_scope,
    write_yaml,
)


def reproduce(gateway: GatewayClient, run_id: str, mode: ReplayMode) -> RunManifest:
    """Reproduce ``run_id`` on the gateway in ``mode``; returns the reproduction's manifest."""
    job = gateway.wait_for_job(gateway.reproduce(run_id, replay_mode=mode).job_id)
    assert job.status is JobStatus.SUCCEEDED and (job.job_kind, job.target_ref_id) == (
        JobKind.REPRODUCE,
        run_id,
    )
    return gateway.get_run(job.result["run_id"])


def assert_same_run(actual: RunManifest, expected: RunManifest) -> None:
    assert actual.metrics_summary == expected.metrics_summary
    assert actual.artifact_checksums == expected.artifact_checksums
    assert actual.build_plan_digest == expected.build_plan_digest
    assert actual.materialized_ir_digests == expected.materialized_ir_digests


# --------------------------------------------------------------------------
# Repeating a run
# --------------------------------------------------------------------------


def test_gc5a_repeating_a_run_from_the_command_line_archives_the_same_run_with_the_same_bytes(
    runner: CliRunner, tmp_path: Path
) -> None:
    """``wsim run`` twice: one run record, not two — the second execution reproduced the first."""
    scenario = (
        jammed_link_builder()
        .with_control("sensing", lenient_sensing(), scope=victims_scope())
        .with_control("hop", lenient_hop(), scope=victims_scope())
        .build()
    )
    scenario_file = write_yaml(tmp_path, "jammed.yaml", scenario.model_dump(mode="json"))
    store_root = tmp_path / "authority"

    def run_once() -> RunManifest:
        result = runner.invoke(
            app,
            ["run", str(scenario_file), "--store-root", str(store_root), "--json"],
        )
        assert result.exit_code == 0, result.output
        return RunManifest.model_validate(json.loads(result.stdout))

    first = run_once()
    second = run_once()

    assert second == first
    assert first.runner_state.value == "succeeded"
    assert set(first.artifact_checksums) == {"packet_trace", "event_trace", "control_replay_log"}
    with SqliteArtifactStore(store_root) as store:
        assert [manifest.run_id for manifest in store.list_runs()] == [first.run_id]


def test_gc5b_a_controlled_run_is_reproduced_bit_for_bit_from_its_action_log_and_live(
    store: SqliteArtifactStore, executor: RunExecutor, gateway: GatewayClient
) -> None:
    parent = executor.run_scenario(
        jammed_link_builder()
        .with_control("sensing", lenient_sensing(), scope=victims_scope())
        .with_control("hop", lenient_hop(), scope=victims_scope())
        .build(),
        store,
    )
    assert parent.metrics_summary.control_decisions_count == 6
    replayed = reproduce(gateway, parent.run_id, ReplayMode.ACTION_LOG_REPLAY)
    rerun = reproduce(gateway, parent.run_id, ReplayMode.LIVE_REEXEC)

    for reproduction in (replayed, rerun):
        assert reproduction.run_id != parent.run_id
        assert reproduction.parent_run_id == parent.run_id
        assert_same_run(reproduction, parent)
    assert replayed.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert rerun.replay_mode is ReplayMode.LIVE_REEXEC
    # The decisions the reproduction archived are the decisions the parent took.
    assert [entry.actions for entry in control_log(store, replayed)] == [
        entry.actions for entry in control_log(store, parent)
    ]
    # Repeating a reproduction addresses the same reproduction.
    assert reproduce(gateway, parent.run_id, ReplayMode.ACTION_LOG_REPLAY) == replayed


# --------------------------------------------------------------------------
# Repeating a sweep
# --------------------------------------------------------------------------


def test_gc5c_an_experiment_over_the_shared_gpu_pool_repeats_to_the_same_runs_and_traces(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    spec = ExperimentSpec(
        experiment_id="gc-5-seeds",
        scenario=small_marl_mesh(),
        seed_list=(1, 2, 3),
        max_cpu_workers=3,
        gpu_worker_slots=2,
    )

    first = run_experiment(spec, store, executor=executor)
    second = run_experiment(spec, store, executor=executor)

    assert first.status == second.status == "succeeded"
    assert second.run_ids == first.run_ids
    for again, before in zip(second.variants, first.variants, strict=True):
        assert again.metrics_summary == before.metrics_summary
        assert again.artifact_checksums == before.artifact_checksums
        assert again.build_plan_digest == before.build_plan_digest
    assert len(store.list_runs("gc-5-seeds")) == 3
    # The seeds differ, and so do the runs they produce.
    assert len({variant.artifact_checksums["packet_trace"] for variant in first.variants}) == 3
    assert first.gpu_pool_stats is not None and first.gpu_pool_stats.max_slots == 2
