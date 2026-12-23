"""Seam S5 — ``wsim gateway`` and ``--gateway-url``: the authoring host's side of the flow.

``wsim gateway serve`` is started here as the real console script in a child process, and every
remote command is then driven against it over HTTPS — as a DGX Spark workstation would, trusting
the self-signed certificate the gateway printed the path of.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO, cast

import pytest
from typer.testing import CliRunner

from wsim.contracts import (
    EngineCapabilityManifest,
    JobResponse,
    JobStatus,
    ReplayMode,
    RunManifest,
    RunMetricsResponse,
)
from wsim.gateway import GATEWAY_CA_FILE_ENV, TOKEN_ENV, GatewayClient
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    EngineProbe,
    console_script,
    live_gateway,
    make_access_token,
    make_service,
    make_user,
    plain_link,
    write_yaml,
)

READY = "Uvicorn running on "
CERTIFICATE = "TLS certificate: "
TOKEN = "access token: "
#: The password the first administrator is created with, typed twice for the command.
BOOTSTRAP_PASSWORD = "the-cli-password"
#: Startup of a Python server process; generous, as a loaded shared host starts slowly.
STARTUP_TIMEOUT_S = 120.0


class ServedGateway:
    """``wsim gateway serve`` running as a child process, exactly as a user starts it.

    The gateway generates its own self-signed certificate; ``cert_path`` is the path it printed,
    the one a client trusts it by. ``token`` is the access token the first administrator was
    created with before the server started.
    """

    def __init__(self, store_root: Path) -> None:
        self.store_root = store_root
        self.token = ""
        self._process: subprocess.Popen[str] | None = None
        self.url = ""
        self.cert_path: Path | None = None
        self.log: list[str] = []

    def __enter__(self) -> ServedGateway:
        self._process = subprocess.Popen(
            [
                console_script(),
                "gateway",
                "serve",
                "--port",
                "0",  # any free port: the address is read back from the server's own log
                "--store-root",
                str(self.store_root),
                "--log-level",
                "info",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        stdout = cast(TextIO, self._process.stdout)
        lines: queue.Queue[str] = queue.Queue()

        def pump() -> None:
            for line in stdout:
                lines.put(line)

        threading.Thread(target=pump, daemon=True).start()
        while True:
            try:
                line = lines.get(timeout=STARTUP_TIMEOUT_S)
            except queue.Empty as error:
                raise AssertionError("the gateway did not start") from error
            self.log.append(line)
            if line.startswith(CERTIFICATE):
                self.cert_path = Path(line.split(CERTIFICATE, 1)[1].strip())
            if READY in line:
                self.url = line.split(READY, 1)[1].split(" ", 1)[0].strip()
                return self

    def __exit__(self, *exc_info: object) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=60.0)
            except subprocess.TimeoutExpired:
                self._process.kill()


def create_first_administrator(store_root: Path) -> str:
    """Bootstrap ``store_root`` with the ``gateway create-administrator`` command, as an operator
    does before the first serve, and return the token it printed."""
    done = subprocess.run(
        [
            console_script(),
            "gateway",
            "create-administrator",
            "admin",
            "--store-root",
            str(store_root),
        ],
        input=f"{BOOTSTRAP_PASSWORD}\n{BOOTSTRAP_PASSWORD}\n",
        capture_output=True,
        text=True,
        timeout=300.0,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    for line in done.stdout.splitlines():
        if line.startswith(TOKEN):
            return line.removeprefix(TOKEN).strip()
    raise AssertionError(f"create-administrator printed no token: {done.stdout!r}")


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ServedGateway]:
    store_root = tmp_path / "authority"
    token = create_first_administrator(store_root)
    monkeypatch.setenv(TOKEN_ENV, token)
    with ServedGateway(store_root) as gateway:
        cert_path = gateway.cert_path
        assert cert_path is not None  # the gateway prints its certificate before it starts serving
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(cert_path))
        gateway.token = token
        yield gateway


def wsim() -> Any:
    from wsim.cli.main import app

    return app


def remote(runner: CliRunner, gateway_url: str, *args: str) -> Any:
    return runner.invoke(wsim(), [*args, "--gateway-url", gateway_url])


def printed_json(result: Any) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


# --------------------------------------------------------------------------
# The served gateway
# --------------------------------------------------------------------------


def test_serve_runs_a_real_gateway_and_every_remote_command_talks_to_it(
    runner: CliRunner, served: ServedGateway, files: dict[str, Path]
) -> None:
    assert served.url.startswith("https://127.0.0.1:")
    with GatewayClient(
        served.url, verify=served.cert_path, token=served.token, timeout_s=60.0
    ) as direct:
        health = direct.health()
    assert (health.status, health.gpu_worker_slots) == ("ok", 1)

    # What the compute host can execute.
    manifest = EngineCapabilityManifest.model_validate(
        printed_json(remote(runner, served.url, "gateway", "capabilities", "--json"))
    )
    assert manifest.engine_capability_api == "1.0.0"

    # Dry-run compilation on the gateway.
    validated = printed_json(
        remote(runner, served.url, "validate", str(files["scenario"]), "--json")
    )
    assert validated["valid"] is True

    # A single run, submitted from the authoring host and followed to its end.
    submitted = printed_json(
        remote(
            runner,
            served.url,
            "gateway",
            "submit",
            "--scenario",
            str(files["scenario"]),
            "--idempotency-key",
            "dgx-spark/run-1",
            "--submitted-host",
            "dgx-spark",
            "--json",
        )
    )
    job = JobResponse.model_validate(submitted["job"])
    run = RunManifest.model_validate(submitted["run"])
    assert job.status is JobStatus.SUCCEEDED and job.submitted_host == "dgx-spark"
    assert job.target_ref_id == run.run_id
    assert run.metrics_summary.total_e2e_packets_delivered == 5

    # Submitted without waiting, then followed by its job id.
    queued = JobResponse.model_validate(
        printed_json(
            remote(
                runner,
                served.url,
                "gateway",
                "submit",
                "--scenario",
                str(files["scenario"]),
                "--no-wait",
                "--json",
            )
        )["job"]
    )
    assert queued.status in (JobStatus.PENDING, JobStatus.RUNNING)
    followed = printed_json(
        remote(runner, served.url, "gateway", "status", queued.job_id, "--wait", "--json")
    )
    assert (followed["job_id"], followed["status"]) == (queued.job_id, "succeeded")

    # Metrics, a reproduction, and a sweep — all on the gateway.
    metrics = RunMetricsResponse.model_validate(
        printed_json(remote(runner, served.url, "gateway", "metrics", run.run_id, "--json"))
    )
    assert metrics.run_id == run.run_id
    reproduced = printed_json(
        remote(
            runner, served.url, "reproduce", run.run_id, "--replay-mode", "live_reexec", "--json"
        )
    )
    assert reproduced["job"]["status"] == "succeeded"
    assert reproduced["run"]["parent_run_id"] == run.run_id
    assert reproduced["run"]["replay_mode"] == ReplayMode.LIVE_REEXEC.value
    swept = printed_json(
        remote(runner, served.url, "experiment", str(files["experiment"]), "--json")
    )
    assert swept["job"]["job_kind"] == "experiment"
    assert (swept["report"]["run_count"], swept["report"]["succeeded"]) == (4, 4)
    summary = remote(runner, served.url, "gateway", "status", job.job_id)
    assert summary.exit_code == 0 and f"job {job.job_id}: succeeded" in summary.output

    # The authoritative records are where the gateway was told to keep its store.
    with SqliteArtifactStore(served.store_root) as store:
        assert store.get_job(job.job_id).submitted_host == "dgx-spark"
        assert store.get_run_manifest(run.run_id) == run
        assert len(store.list_runs("cli-sweep")) == 4


def test_the_gateway_address_comes_from_the_environment_too(
    runner: CliRunner, served: ServedGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WSIM_GATEWAY_URL", served.url)

    manifest = printed_json(runner.invoke(wsim(), ["gateway", "capabilities", "--json"]))

    assert manifest["engine_capability_api"] == "1.0.0"


# --------------------------------------------------------------------------
# When it cannot be reached, or refuses
# --------------------------------------------------------------------------


def test_when_no_gateway_is_listening_the_remote_commands_say_so(runner: CliRunner) -> None:
    silent = "http://127.0.0.1:1"  # nothing listens on port 1

    as_json = remote(runner, silent, "gateway", "capabilities", "--json")
    as_text = remote(runner, silent, "gateway", "capabilities")

    assert as_json.exit_code == 1
    assert json.loads(as_json.stdout)["error_code"] == "GATEWAY_UNREACHABLE"
    assert as_text.exit_code == 1 and "GATEWAY_UNREACHABLE" in as_text.output


def test_submit_takes_exactly_one_payload(runner: CliRunner) -> None:
    neither = runner.invoke(wsim(), ["gateway", "submit", "--json"])
    both = runner.invoke(
        wsim(),
        ["gateway", "submit", "--scenario", "a.yaml", "--experiment", "b.yaml", "--json"],
    )

    for refused in (neither, both):
        assert refused.exit_code == 1
        envelope = json.loads(refused.stdout)
        assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR"
        assert envelope["details"]["reason"] == "one_payload_required"


def test_the_status_of_an_unknown_job_is_reported_and_exits_1(
    runner: CliRunner, served: ServedGateway
) -> None:
    refused = remote(runner, served.url, "gateway", "status", "job-nowhere", "--json")

    assert refused.exit_code == 1
    assert json.loads(refused.stdout)["error_code"] == "RESOURCE_NOT_FOUND"


def test_a_failed_job_makes_submit_exit_1_and_say_what_went_wrong(
    runner: CliRunner, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = EngineProbe()
    probe.fail = True
    service = make_service(store, executor=RunExecutor(engine_factory=probe))
    scenario = write_yaml(store.root.parent, "failing.yaml", plain_link().model_dump(mode="json"))
    with live_gateway(service) as live:
        cert_path = live.cert_path
        assert cert_path is not None  # the live gateway generates its certificate before serving
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(cert_path))
        monkeypatch.setenv(TOKEN_ENV, make_access_token(store, make_user(store)))
        result = remote(
            runner, live.url, "gateway", "submit", "--scenario", str(scenario), "--json"
        )
    service.close()

    assert result.exit_code == 1
    job = JobResponse.model_validate(json.loads(result.stdout)["job"])
    assert job.status is JobStatus.FAILED
    assert job.error_code == "ENGINE_EXECUTION_ERROR"
    assert "engine probe was asked to fail" in job.result["error"]["message"]
