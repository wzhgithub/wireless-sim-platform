"""GC-7 — the dual-host flow over live HTTPS: remote submit / status / reproduce, concurrent
multi-Runner execution multiplexed over bounded ``gpu_worker_slots``, and ``ACTION_LOG_REPLAY``.

A gateway served by uvicorn is the compute host (x86_64 + RTX 5090, two GPU inference slots). An
authoring client — and the ``wsim`` CLI, trusting the self-signed certificate the gateway
presents — drive it from the other side of the socket: two sweeps of GPU-pooled controllers and
several single runs execute at once, and nothing exceeds the host's slots or loses a decision to
the contention.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from wsim.cli.main import app
from wsim.contracts import ExperimentSpec, JobResponse, JobStatus, ReplayMode
from wsim.gateway import GATEWAY_CA_FILE_ENV, TOKEN_ENV, GatewayClient
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    AUTHORING_HOST,
    golden_plugins,
    holding_policy,
    live_gateway,
    make_access_token,
    make_service,
    make_user,
    small_marl_mesh,
    write_yaml,
)

#: GPU inference slots of the compute host.
HOST_SLOTS = 2
#: Decision instants of a 0.45 s run under the official 200 ms trigger: t = 0.0, 0.2, 0.4.
DECISIONS_PER_RUN = 3


def sweep(index: int) -> ExperimentSpec:
    """Four seeds of the GPU-pooled mesh; the experiment's runs share two slots."""
    return ExperimentSpec(
        experiment_id=f"gc-7-sweep-{index}",
        scenario=small_marl_mesh(),
        seed_list=tuple(range(4 * index + 1, 4 * index + 5)),
        max_cpu_workers=4,
        gpu_worker_slots=2,
    )


def test_gc7a_concurrent_runners_multiplex_the_hosts_gpu_slots_without_contention_failures(
    store: SqliteArtifactStore,
) -> None:
    # One ledger for every policy object the host builds, whichever job's pool it belongs to.
    ledger = {"active": 0, "peak": 0, "batches": 0}
    plugins = golden_plugins(store, policy=holding_policy(hold_s=0.02, ledger=ledger))
    service = make_service(
        store,
        executor=RunExecutor(plugins=plugins),
        gpu_worker_slots=HOST_SLOTS,
        max_job_workers=4,
    )
    with (
        live_gateway(service) as live,
        GatewayClient(
            live.url,
            verify=live.cert_path,
            token=make_access_token(store, make_user(store, username="admin", admin=True)),
            timeout_s=120.0,
        ) as dgx,
    ):
        health = dgx.health()
        assert (health.status, health.host_arch.value) == ("ok", "linux/amd64")
        assert (health.gpu_model, health.gpu_worker_slots) == (
            "NVIDIA GeForce RTX 5090",
            HOST_SLOTS,
        )

        # A controlled run, whose decisions are archived for the reproduction further down.
        parent_job = dgx.wait_for_job(
            dgx.submit_scenario(small_marl_mesh(), idempotency_key="dgx-spark/gc-7/parent").job_id
        )
        assert parent_job.status is JobStatus.SUCCEEDED and parent_job.target_ref_id
        parent = dgx.get_run(parent_job.target_ref_id)
        assert parent.metrics_summary.control_decisions_count == DECISIONS_PER_RUN

        # Two sweeps of four Runners each and two single runs, all submitted at once.
        submitted = [dgx.submit_experiment(sweep(index)) for index in (1, 2)]
        submitted += [
            dgx.submit_scenario(small_marl_mesh(), submitted_host=AUTHORING_HOST) for _ in range(2)
        ]
        finished = [dgx.wait_for_job(job.job_id) for job in submitted]

        assert all(job.status is JobStatus.SUCCEEDED for job in finished), [
            job.result for job in finished
        ]
        # Eleven controlled runs asked the host for their batches, and every batch was
        # answered by the policy itself: no timeout, no race, no lost decision.
        runs = 1 + 2 * 4 + 2
        assert ledger["batches"] == runs * DECISIONS_PER_RUN
        assert ledger["active"] == 0
        # At most two batches were ever in flight on the host — across every job's pool at
        # once, as the policies themselves counted, not only within each experiment.
        assert 1 <= ledger["peak"] <= HOST_SLOTS
        for job in finished[:2]:
            stats = job.result["gpu_pool_stats"]
            assert stats["max_slots"] == 2  # the bound the experiment asked for
            assert 1 <= stats["peak_concurrent_slots"] <= 2
            assert stats["active_slots"] == 0
            assert stats["total_batches_served"] == 4 * DECISIONS_PER_RUN
        for job in finished:
            for variant in job.result.get("variants", []):
                metrics = variant["metrics"]
                assert metrics["control_decisions_count"] == DECISIONS_PER_RUN
                assert metrics["control_fallback_count"] == 0
        assert store.get_experiment("gc-7-sweep-1")[1] == "succeeded"
        assert len(store.list_runs("gc-7-sweep-2")) == 4

        # Reproduction from the recorded decisions: bit-exact, with no policy run at all.
        replay_job = dgx.wait_for_job(dgx.reproduce(parent.run_id).job_id)
        replayed = dgx.get_run(replay_job.result["run_id"])
        assert replayed.replay_mode is ReplayMode.ACTION_LOG_REPLAY
        assert replayed.artifact_checksums == parent.artifact_checksums
        assert replayed.metrics_summary == parent.metrics_summary
        assert ledger["batches"] == runs * DECISIONS_PER_RUN

        # Executed live instead, the policies run again and reach the same run.
        live_job = dgx.wait_for_job(
            dgx.reproduce(parent.run_id, replay_mode=ReplayMode.LIVE_REEXEC).job_id
        )
        rerun = dgx.get_run(live_job.result["run_id"])
        assert rerun.artifact_checksums == parent.artifact_checksums
        assert ledger["batches"] == (runs + 1) * DECISIONS_PER_RUN
    service.close()


def test_gc7b_the_authoring_host_drives_the_live_gateway_with_the_wsim_cli(
    runner: CliRunner,
    store: SqliteArtifactStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = make_service(store, executor=RunExecutor(plugins=golden_plugins(store)))
    experiment = {
        "experiment_id": "gc-7-cli-sweep",
        "scenario": small_marl_mesh().model_dump(mode="json"),
        "seed_list": [42, 43],
        "max_cpu_workers": 2,
        "gpu_worker_slots": 2,
    }
    scenario_file = write_yaml(tmp_path, "mesh.yaml", small_marl_mesh().model_dump(mode="json"))
    experiment_file = write_yaml(tmp_path, "sweep.yaml", experiment)
    with live_gateway(service) as live:
        cert_path = live.cert_path
        assert cert_path is not None  # the live gateway generates its certificate before serving
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(cert_path))
        monkeypatch.setenv(
            TOKEN_ENV, make_access_token(store, make_user(store, username="admin", admin=True))
        )
        url = ["--gateway-url", live.url]

        def wsim(*args: str) -> dict[str, Any]:
            result = runner.invoke(app, [*args, "--json", *url])
            assert result.exit_code == 0, result.output
            printed: dict[str, Any] = json.loads(result.stdout)
            return printed

        submitted = wsim(
            "gateway",
            "submit",
            "--scenario",
            str(scenario_file),
            "--idempotency-key",
            "dgx-spark/gc-7/cli",
            "--submitted-host",
            AUTHORING_HOST,
        )
        job = JobResponse.model_validate(submitted["job"])
        run = submitted["run"]

        assert job.status is JobStatus.SUCCEEDED and job.submitted_host == AUTHORING_HOST
        status = wsim("gateway", "status", job.job_id)
        metrics = wsim("gateway", "metrics", run["run_id"])
        assert status["status"] == "succeeded"
        assert sorted(metrics) == ["analysis_reports", "confidence_level", "metrics", "run_id"], (
            metrics
        )
        assert metrics["metrics"] == run["metrics_summary"] and metrics["analysis_reports"]

        replay = wsim("reproduce", run["run_id"], "--replay-mode", "action_log_replay")
        assert replay["run"]["parent_run_id"] == run["run_id"]
        assert replay["run"]["artifact_checksums"] == run["artifact_checksums"]

        report = wsim("experiment", str(experiment_file))["report"]
        assert (report["run_count"], report["succeeded"], report["failed"]) == (2, 2, 0)
    service.close()
