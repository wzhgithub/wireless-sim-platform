"""Seam S5 — the policy trained beforehand, run through ``wsim run`` on this host (ADR-0016).

``wsim run`` makes one run on the local machine and builds no experiment around it, so it used to
refuse every ``Control Policy Plugin`` in ``shared_gpu_pool`` isolation — the trained example
policy among them. The owner decided otherwise on 2026-12-27: the command now builds a pool of
inference of its own for the one run it makes, from the registry of the host, as the scheduler
builds one for an experiment. So a scenario that binds the example policy must run through
``wsim run`` on the platform's own registry — controlled throughout, no decision answered by a
fallback action — and its manifest must record the model and the device the batches were computed
on, read from the pool that computed them.

The pool belongs to that one run: it is closed when the run ends, by its success or its failure,
and nothing of it stays running. A scenario that binds no such policy gets no pool at all and gives
the run id and the digests it gave when no pool existed.
"""

from __future__ import annotations

import json
import multiprocessing
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import wsim.scheduler.executor
from plugins_examples.trained_mcs_policy import (
    SHIPPED_WEIGHTS_SHA256,
    TRAINED_MCS,
    TrainedMcsPolicy,
    trained_mcs_manifest,
)
from wsim.contracts import (
    ControlScope,
    EngineExecutionError,
    ResourceNotFoundError,
    RunManifest,
    RunnerState,
    ScenarioSpec,
    WsimError,
)
from wsim.contracts.models import PolicyModelRecord
from wsim.gpu_pool import SharedGpuInferencePool, model_compute_device
from wsim.scheduler import EXPERIMENT_SUCCEEDED, ExperimentReport, RunExecutor, official_plugins
from wsim.store import SqliteArtifactStore

from .support import EngineProbe, control_binding, plain_link, write_yaml

TRAINED = f"{TRAINED_MCS}@1.0.0"
KEY = (TRAINED_MCS, "1.0.0")
#: Decisions of a 0.3 s run under the default 100 ms trigger: t = 0.0, 0.1, 0.2.
DECISIONS = 3


@pytest.fixture
def pools(monkeypatch: pytest.MonkeyPatch) -> list[SharedGpuInferencePool]:
    """Every inference pool the executor builds while the test runs, in the order it built them.

    The platform's own pool, unchanged: the fixture only lists each instance as it is made, so a
    test can ask the pool a run built what became of it once the run is over.
    """
    built: list[SharedGpuInferencePool] = []

    class Listed(SharedGpuInferencePool):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(wsim.scheduler.executor, "SharedGpuInferencePool", Listed)
    return built


def trained_link() -> ScenarioSpec:
    """The plain link under the trained MCS policy, bound by the id the registry serves it under."""
    binding = control_binding("mcs", trained_mcs_manifest(), scope=ControlScope(all_nodes=True))
    return plain_link(duration_s=0.3).model_copy(update={"plugin_bindings": {"mcs": binding}})


def scenario_file(tmp_path: Path, scenario: ScenarioSpec) -> Path:
    return write_yaml(tmp_path, "scenario.yaml", scenario.model_dump(mode="json"))


def invoke(runner: CliRunner, store_root: Path, *args: str) -> Any:
    from wsim.cli.main import app as wsim

    return runner.invoke(wsim, [*args, "--store-root", str(store_root)])


def output_json(result: Any) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def run_through_the_command(runner: CliRunner, store_root: Path, file: Path) -> RunManifest:
    printed = invoke(runner, store_root, "run", str(file), "--json")
    return RunManifest.model_validate(output_json(printed))


# --------------------------------------------------------------------------
# The trained policy through the command
# --------------------------------------------------------------------------


def test_a_scenario_under_the_trained_policy_runs_through_wsim_run(
    runner: CliRunner, tmp_path: Path
) -> None:
    store_root = tmp_path / "authority"
    file = scenario_file(tmp_path, trained_link())

    run = run_through_the_command(runner, store_root, file)

    with SqliteArtifactStore(store_root) as store:
        assert store.get_run_manifest(run.run_id) == run
    assert run.metrics_summary.control_decisions_count == DECISIONS
    assert run.metrics_summary.control_fallback_count == 0  # controlled throughout
    handed = model_compute_device()  # the device the pool the run built computes on
    assert run.model_policies == {
        TRAINED: PolicyModelRecord(
            device=handed.device, backend=handed.backend, model_sha256=SHIPPED_WEIGHTS_SHA256
        )
    }
    summary = invoke(runner, store_root, "run", str(file))
    assert summary.exit_code == 0, summary.output
    assert f"run {run.run_id}: " in summary.stdout


def test_wsim_run_decides_what_the_scheduler_does_for_the_same_scenario_and_seed(
    runner: CliRunner, tmp_path: Path
) -> None:
    """The pool the command builds serves as the scheduler's does: same scenario and seed, same
    digests — the control replay log among them — as the run of an experiment."""
    store_root = tmp_path / "authority"
    run = run_through_the_command(runner, store_root, scenario_file(tmp_path, trained_link()))
    experiment = {
        "experiment_id": "trained-sweep",
        "scenario": trained_link().model_dump(mode="json"),
        "seed_list": [42],
        "gpu_worker_slots": 1,
    }
    sweep_file = write_yaml(tmp_path, "sweep.yaml", experiment)

    report = ExperimentReport.model_validate(
        output_json(invoke(runner, store_root, "experiment", str(sweep_file), "--json"))
    )

    assert report.status == EXPERIMENT_SUCCEEDED
    (variant,) = report.variants
    assert variant.run_id is not None and variant.run_id != run.run_id  # another submission
    assert "control_replay_log" in run.artifact_checksums  # the decisions are among the digests
    assert variant.artifact_checksums == run.artifact_checksums


def test_the_pool_wsim_run_built_is_closed_when_the_run_ends_and_nothing_of_it_stays_running(
    runner: CliRunner, tmp_path: Path, pools: list[SharedGpuInferencePool]
) -> None:
    threads_before = set(threading.enumerate())
    children_before = set(multiprocessing.active_children())

    run = run_through_the_command(
        runner, tmp_path / "authority", scenario_file(tmp_path, trained_link())
    )

    (pool,) = pools
    # One run submits one batch at a time: one slot is all it can use, which is what it got.
    assert pool.max_slots == 1
    assert pool.stats().total_batches_served == DECISIONS  # the run's batches went through it
    assert pool.stats().active_slots == 0
    assert pool.health().ready is False  # closed: it takes no policy any more
    with pytest.raises(WsimError) as refused:
        pool.register_policy(TRAINED_MCS, "1.0.0", TrainedMcsPolicy)
    assert refused.value.details["reason"] == "pool_closed"
    assert run.metrics_summary.control_fallback_count == 0
    assert set(threading.enumerate()) - threads_before == set()  # no thread the run left behind
    assert set(multiprocessing.active_children()) - children_before == set()


def test_a_scenario_that_binds_no_such_policy_gets_no_pool_and_gives_what_it_gave(
    runner: CliRunner, tmp_path: Path, pools: list[SharedGpuInferencePool]
) -> None:
    """A terrestrial run notices nothing of this: no pool is built for it — not even the search
    for the host's device — and its run id and digests are those of a run compiled and executed
    with no pool handed to it, which is all ``wsim run`` did before."""
    scenario = plain_link(duration_s=0.3)
    store_root = tmp_path / "authority"

    with SqliteArtifactStore(store_root) as store:
        executor = RunExecutor()
        expected = executor.execute(executor.compile(scenario, store), store)

    run = run_through_the_command(runner, store_root, scenario_file(tmp_path, scenario))

    assert pools == []
    assert run.model_policies == {}
    assert run == expected


# --------------------------------------------------------------------------
# The pool belongs to the run
# --------------------------------------------------------------------------


def test_the_pool_is_closed_when_the_run_fails(
    store: SqliteArtifactStore, pools: list[SharedGpuInferencePool]
) -> None:
    probe = EngineProbe()
    probe.fail = True  # the engine fails at its first step, after the pool was built
    executor = RunExecutor(engine_factory=probe)

    with pytest.raises(EngineExecutionError, match="asked to fail") as failed:
        executor.run_scenario(trained_link(), store)

    (pool,) = pools
    assert pool.stats().active_slots == 0
    assert pool.health().ready is False
    # The run ended as a failure of the engine, and left its own record as any failed run does.
    (record,) = store.list_runs()
    assert record.run_id == failed.value.details["run_id"]
    assert record.runner_state is RunnerState.RUN_FAILED


def test_a_pooled_policy_the_registry_cannot_serve_is_refused_before_any_engine_starts(
    store: SqliteArtifactStore, pools: list[SharedGpuInferencePool]
) -> None:
    """Otherwise the pool would fail every batch and the bridge answer each with a fallback
    action: a run that looks finished and was never controlled."""
    catalog = official_plugins()
    unserving = replace(
        catalog, pool_policies={key: f for key, f in catalog.pool_policies.items() if key != KEY}
    )
    probe = EngineProbe()
    executor = RunExecutor(plugins=unserving, engine_factory=probe)

    with pytest.raises(ResourceNotFoundError) as refused:
        executor.run_scenario(trained_link(), store)

    assert refused.value.details["reason"] == "policy_not_registered"
    assert refused.value.details["plugins"] == [TRAINED]
    assert probe.snapshot()["started"] == 0
    assert pools == []
    assert store.list_runs() == []


def test_a_pool_handed_to_the_run_is_used_and_left_to_whoever_handed_it(
    store: SqliteArtifactStore, pools: list[SharedGpuInferencePool]
) -> None:
    supplied = SharedGpuInferencePool(max_slots=1, policies={KEY: TrainedMcsPolicy})
    try:
        run = RunExecutor().run_scenario(trained_link(), store, gpu_pool=supplied)
        still_open = supplied.health().ready  # a supplied pool belongs to whoever supplied it
    finally:
        supplied.close()

    assert run.metrics_summary.control_fallback_count == 0
    assert supplied.stats().total_batches_served == DECISIONS
    assert still_open
    assert pools == []
