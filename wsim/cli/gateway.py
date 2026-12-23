"""``wsim gateway`` — the Remote Job Gateway from both sides of the dual-host flow.

On the compute host (the x64 + RTX 5090 server holding the authoritative store)::

    wsim gateway create-administrator alice   # once, before any user exists
    wsim gateway serve --host 0.0.0.0 --port 8000 --gpu-worker-slots 4

``create-administrator`` opens the first account of the host and prints one access token for it
and the path of the gateway's certificate. The gateway serves HTTPS only, with an
administrator-configured certificate (``--tls-certfile``/``--tls-keyfile``) or, when none is
configured, a self-signed one the platform generates under ``--tls-dir`` — its path is printed at
start-up, so a client can trust it.

On the authoring host (a DGX Spark workstation, where scenarios are written and agents work)::

    wsim gateway capabilities
    wsim gateway submit --scenario sweep.yaml --preset backbone.yaml
    wsim gateway status <job_id> --wait
    wsim gateway metrics <run_id>

The remote commands identify the user by the access token ``$WSIM_GATEWAY_TOKEN`` names, the
gateway refuses every request without one, and the remote commands only talk ``/api/v1`` through
:class:`wsim.gateway.GatewayClient`, failing with the gateway's own typed error when it refuses
something.
"""

from __future__ import annotations

import getpass
import socket
import sys
from pathlib import Path

import typer

from wsim.cli.common import (
    GATEWAY_URL,
    IDEMPOTENCY_KEY,
    JSON_OUTPUT,
    NO_CACHE,
    NO_WAIT,
    PRESETS,
    STORE_ROOT,
    SUBMITTED_HOST,
    TIMEOUT_S,
    describe_job,
    emit,
    exit_unless_accepted,
    follow_job,
    handles_errors,
    load_experiment,
    load_scenario,
    register_remote_presets,
)
from wsim.contracts import JobStatus, SchemaValidationError
from wsim.gateway import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    TERMINAL_JOB_STATUSES,
    GatewayClient,
    create_gateway_app,
    ensure_certificate,
    identity,
    serve_gateway,
    serving_material,
)
from wsim.scheduler.store_root import default_store_root
from wsim.store import SqliteArtifactStore

__all__ = ["gateway_app"]

gateway_app = typer.Typer(
    name="gateway",
    help="Serve the Remote Job Gateway, or use one from a remote authoring host.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

# Options and arguments of single commands. One object per flag, defined once.
HOST: str = typer.Option(DEFAULT_HOST, "--host", help="Address to listen on.")
PORT: int = typer.Option(DEFAULT_PORT, "--port", help="Port to listen on.")
GPU_WORKER_SLOTS: int = typer.Option(
    1, "--gpu-worker-slots", min=1, help="GPU inference slots this host shares between jobs."
)
MAX_JOB_WORKERS: int = typer.Option(
    2, "--max-job-workers", min=1, help="Jobs this host executes at the same time."
)
LOG_LEVEL: str = typer.Option("info", "--log-level", help="Uvicorn log level.")
TLS_CERTFILE: Path | None = typer.Option(
    None, "--tls-certfile", help="TLS certificate file (PEM) to serve HTTPS with."
)
TLS_KEYFILE: Path | None = typer.Option(
    None, "--tls-keyfile", help="TLS private key file (PEM) of the certificate."
)
TLS_DIR: Path | None = typer.Option(
    None,
    "--tls-dir",
    help=(
        "Directory of the generated self-signed certificate"
        " (default: a 'tls' directory under the store root)."
    ),
)
SCENARIO_OPTION: Path | None = typer.Option(
    None, "--scenario", help="ScenarioSpec file (YAML or JSON) for a single-run job."
)
EXPERIMENT_OPTION: Path | None = typer.Option(
    None, "--experiment", help="ExperimentSpec file (YAML or JSON) for an experiment job."
)
JOB_ID: str = typer.Argument(help="Id of the job.")
RUN_ID: str = typer.Argument(help="Id of the run.")
ADMINISTRATOR: str = typer.Argument(help="Username of the first administrator.")
WAIT: bool = typer.Option(False, "--wait", help="Wait until the job ends.")


@gateway_app.command("create-administrator")
@handles_errors
def create_administrator(
    username: str = ADMINISTRATOR,
    store_root: Path | None = STORE_ROOT,
    tls_dir: Path | None = TLS_DIR,
) -> None:
    """Create the first administrator of this host's store, and one access token for them.

    Asks for the password twice without echoing it, refuses once any user exists, and prints the
    access token to use as ``$WSIM_GATEWAY_TOKEN`` and the path of the gateway's certificate to
    trust the deployment by. Run it once, before ``gateway serve``, on the compute host.
    """
    first = _read_password("Password: ")
    if first != _read_password("Confirm the password: "):
        raise SchemaValidationError(
            "the two password entries do not match; nothing was created",
            details={"reason": "passwords_differ"},
        )
    root = store_root if store_root is not None else default_store_root()
    cert_path, _ = ensure_certificate(
        tls_dir if tls_dir is not None else root / "tls", names=generated_names()
    )
    with SqliteArtifactStore(root) as store:
        admin = identity.bootstrap_administrator(store, username, first)
        _, token = identity.create_access_token(store, admin, admin.user_id, "bootstrap")
    typer.echo(f"access token: {token}")
    typer.echo(f"TLS certificate: {cert_path}")


def _read_password(prompt: str) -> str:
    """One password entry: hidden while a terminal answers, one line of standard input otherwise.

    Without a terminal — a script or a test driving the command — the password is read from
    standard input instead of asking for keys, so the command works in both settings.
    """
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    typer.echo(prompt, nl=False)
    value = sys.stdin.readline().rstrip("\n")
    typer.echo()  # end the prompt line, as a terminal's Enter would
    return value


@gateway_app.command("serve")
@handles_errors
def serve(
    host: str = HOST,
    port: int = PORT,
    store_root: Path | None = STORE_ROOT,
    tls_certfile: Path | None = TLS_CERTFILE,
    tls_keyfile: Path | None = TLS_KEYFILE,
    tls_dir: Path | None = TLS_DIR,
    gpu_worker_slots: int = GPU_WORKER_SLOTS,
    max_job_workers: int = MAX_JOB_WORKERS,
    log_level: str = LOG_LEVEL,
) -> None:
    """Run the Remote Job Gateway on this host (the authoritative compute host) until Ctrl-C.

    HTTPS only: with ``--tls-certfile`` and ``--tls-keyfile`` the configured pair is served;
    without them a self-signed certificate is generated under ``--tls-dir`` and its path printed.
    """
    root = store_root if store_root is not None else default_store_root()
    ssl_certfile, ssl_keyfile = serving_material(
        tls_certfile,
        tls_keyfile,
        generated_dir=tls_dir if tls_dir is not None else root / "tls",
        names=generated_names(),
    )
    application = create_gateway_app(
        root,
        gpu_worker_slots=gpu_worker_slots,
        max_job_workers=max_job_workers,
    )
    serve_gateway(
        application,
        host=host,
        port=port,
        log_level=log_level,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
    )


def generated_names() -> tuple[str, ...]:
    """The names a generated certificate also covers beyond the defaults: this machine's name,
    when it is one a DNS name can carry."""
    host = socket.gethostname()
    return (host,) if host and host.isascii() else ()


@gateway_app.command("capabilities")
@handles_errors
def capabilities(gateway_url: str = GATEWAY_URL, json_output: bool = JSON_OUTPUT) -> None:
    """Show the Engine Capability Manifest the gateway executes with."""
    with GatewayClient(gateway_url) as gateway:
        manifest = gateway.capabilities()
    emit(
        manifest,
        json_output,
        lambda: (
            f"engine capability API {manifest.engine_capability_api};"
            f" {len(manifest.primitives)} primitives, {len(manifest.knobs)} control knobs;"
            f" {len(manifest.supported_ir_versions)} Materialized IR kinds"
        ),
    )


@gateway_app.command("submit")
@handles_errors
def submit(
    scenario: Path | None = SCENARIO_OPTION,
    experiment: Path | None = EXPERIMENT_OPTION,
    presets: list[Path] = PRESETS,
    no_cache: bool = NO_CACHE,
    idempotency_key: str | None = IDEMPOTENCY_KEY,
    submitted_host: str | None = SUBMITTED_HOST,
    no_wait: bool = NO_WAIT,
    timeout_s: float = TIMEOUT_S,
    gateway_url: str = GATEWAY_URL,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Submit a scenario or an experiment to the gateway and follow it to its end."""
    if (scenario is None) == (experiment is None):
        raise SchemaValidationError(
            "submit exactly one of --scenario (a single run) or --experiment (a sweep)",
            details={"reason": "one_payload_required"},
        )
    with GatewayClient(gateway_url) as gateway:
        register_remote_presets(gateway, presets)
        if scenario is not None:
            job = gateway.submit_scenario(
                load_scenario(scenario),
                no_cache=no_cache,
                idempotency_key=idempotency_key,
                submitted_host=authoring_host(submitted_host),
            )
        else:
            assert experiment is not None  # exactly one of the two payloads is required above
            job = gateway.submit_experiment(
                load_experiment(experiment),
                no_cache=no_cache,
                idempotency_key=idempotency_key,
                submitted_host=authoring_host(submitted_host),
            )
        job, produced = follow_job(gateway, job, wait=not no_wait, timeout_s=timeout_s)
    emit({"job": job, **produced}, json_output, lambda: describe_job(job))
    exit_unless_accepted(job.status)


def authoring_host(submitted_host: str | None) -> str:
    """The authoring host a remote job is recorded under: the one given, else this machine."""
    return socket.gethostname() if submitted_host is None else submitted_host


@gateway_app.command("status")
@handles_errors
def status(
    job_id: str = JOB_ID,
    wait: bool = WAIT,
    timeout_s: float = TIMEOUT_S,
    gateway_url: str = GATEWAY_URL,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Show the state of a job."""
    with GatewayClient(gateway_url) as gateway:
        job = gateway.get_job(job_id)
        if wait and job.status not in TERMINAL_JOB_STATUSES:
            job = gateway.wait_for_job(job_id, timeout_s=timeout_s)
    emit(job, json_output, lambda: describe_job(job))
    if wait and job.status is not JobStatus.SUCCEEDED:
        raise typer.Exit(code=1)


@gateway_app.command("metrics")
@handles_errors
def metrics(
    run_id: str = RUN_ID,
    gateway_url: str = GATEWAY_URL,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Show the metrics and analyzer reports of a run."""
    with GatewayClient(gateway_url) as gateway:
        response = gateway.get_run_metrics(run_id)
    summary = response.metrics
    sinr = "n/a" if summary.mean_sinr_db is None else f"{summary.mean_sinr_db:.1f} dB"
    emit(
        response,
        json_output,
        lambda: (
            f"run {response.run_id} ({response.confidence_level}): delivered"
            f" {summary.total_e2e_packets_delivered}/{summary.total_e2e_packets_sent} packets"
            f" (e2e ratio {summary.e2e_delivery_ratio:.3g}), mean SINR {sinr};"
            f" {len(response.analysis_reports)} analyzer report(s)"
        ),
    )
