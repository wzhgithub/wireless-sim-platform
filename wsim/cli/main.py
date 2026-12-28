"""The ``wsim`` command line interface — the CLI half of Seam S5. ``app`` is the ``wsim`` script.

Two sides of the same platform, one command::

    wsim ingest       bring a raw field export into the store as a Collected Data Asset
    wsim validate     compile a scenario without running it (locally, or on a gateway)
    wsim compile      compile a scenario into its BuildPlan
    wsim run          compile and execute one run locally
    wsim reproduce    reproduce a run from its RunManifest (LIVE_REEXEC / ACTION_LOG_REPLAY)
    wsim experiment   execute an ExperimentSpec locally
    wsim gateway …    serve the Remote Job Gateway, or use one from a remote authoring host

The local commands execute on this host through :mod:`wsim.scheduler`; ``validate``, ``compile``,
``reproduce`` and ``experiment`` take ``--gateway-url`` to do the same work on a Remote Job Gateway
instead. Every command that returns something takes ``--json`` and then prints the platform's own
model as JSON; a failure prints its ``ErrorEnvelope`` and exits with status 1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from wsim.adapters import (
    InterferencePsdAdapter,
    LinkLossOrSnrAdapter,
    PerBlerTableAdapter,
    TleEphemerisAdapter,
    TrajectoryAttitudeAdapter,
    ingest_asset,
)
from wsim.cli.common import (
    EXPERIMENT_FILE,
    IDEMPOTENCY_KEY,
    JSON_OUTPUT,
    NO_CACHE,
    NO_WAIT,
    PRESETS,
    REMOTE_GATEWAY_URL,
    REPLAY_MODE,
    SCENARIO_FILE,
    STORE_ROOT,
    TIMEOUT_S,
    describe_job,
    emit,
    exit_unless_accepted,
    follow_job,
    handles_errors,
    host_name,
    jsonable,
    load_alignment,
    load_binding_map,
    load_experiment,
    load_scenario,
    local_store,
    register_remote_presets,
)
from wsim.cli.gateway import gateway_app
from wsim.cli.gpu_bench import gpu_bench_command
from wsim.cli.mcp import mcp_app
from wsim.contracts import (
    DataAssetKind,
    ResourceNotFoundError,
    RunManifest,
    ValidateResponse,
    WsimError,
)
from wsim.contracts.enums import ReplayMode
from wsim.contracts.protocols import DataAdapterPlugin
from wsim.gateway import GatewayClient
from wsim.scheduler import ExperimentScheduler, envelope_of, official_plugins
from wsim.scheduler.store_root import default_store_root
from wsim.store import SqliteArtifactStore

__all__ = ["app"]

app = typer.Typer(
    name="wsim",
    help="Wireless simulation platform: compile, run, reproduce and sweep scenarios.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(
    gateway_app,
    name="gateway",
    help="Serve the Remote Job Gateway, or use one from a remote authoring host.",
)
app.add_typer(
    mcp_app,
    name="mcp",
    help="Serve the Model Context Protocol (MCP) server over stdio or HTTP.",
)

#: The platform's own data adapters, by ``DataAssetKind``: what ``wsim ingest --adapter`` names.
#: An ephemeris is imported from a snapshot of two-line element sets (ADR-0015); the kind also
#: names it in ``wsim.adapters.ADAPTERS_BY_KIND``, which a gateway's upload reads.
BUILTIN_ADAPTERS: dict[str, type[DataAdapterPlugin]] = {
    DataAssetKind.TRAJECTORY_ATTITUDE.value: TrajectoryAttitudeAdapter,
    DataAssetKind.LINK_LOSS_OR_SNR.value: LinkLossOrSnrAdapter,
    DataAssetKind.INTERFERENCE_PSD.value: InterferencePsdAdapter,
    DataAssetKind.PER_BLER_TABLE.value: PerBlerTableAdapter,
    DataAssetKind.EPHEMERIS.value: TleEphemerisAdapter,
}

# Options and arguments of single commands. One object per flag, defined once.
RAW_URI: Path = typer.Argument(
    help=(
        "Raw field export to ingest (CSV, JSON or Parquet); for an ephemeris, a text file of"
        " two-line element sets."
    )
)
ADAPTER: str = typer.Option(
    ...,
    "--adapter",
    help=(
        "Data adapter for the raw export: one of "
        + " | ".join(BUILTIN_ADAPTERS)
        + ", or the plugin id of a registered DataAdapterPlugin (for example"
        " plugins_examples.vendor_telemetry)."
    ),
)
ASSET_ID: str = typer.Option(..., "--asset-id", help="Id of the Collected Data Asset.")
ASSET_VERSION: str = typer.Option(
    "1.0.0", "--version", help="Version of the asset (immutable once registered)."
)
BINDING: str = typer.Option(
    ...,
    "--binding",
    help="Binding Map: a JSON/YAML file path, or inline JSON mapping raw ids to the scenario.",
)
ALIGNMENT: str | None = typer.Option(
    None,
    "--alignment",
    help="Data alignment policy: a file path or inline JSON (default policy when omitted).",
)
RUN_ID: str = typer.Argument(help="Id of the run to reproduce.")
OUT: Path | None = typer.Option(
    None, "--out", help="Write the BuildPlan to this file instead of standard output."
)
SEED: int | None = typer.Option(
    None, "--seed", help="Run with this base_seed instead of the scenario's."
)


# ---------------------------------------------------------------------------
# Data ingestion (Seam S3)
# ---------------------------------------------------------------------------


@app.command()
@handles_errors
def ingest(
    raw_uri: Path = RAW_URI,
    adapter: str = ADAPTER,
    asset_id: str = ASSET_ID,
    version: str = ASSET_VERSION,
    binding: str = BINDING,
    alignment: str | None = ALIGNMENT,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Convert a raw export into an immutable Collected Data Asset in the store."""
    plugin = _adapter(adapter)
    store = SqliteArtifactStore(store_root if store_root is not None else default_store_root())
    with store:
        asset = ingest_asset(
            plugin,
            str(raw_uri),
            asset_id,
            version,
            load_binding_map(binding),
            load_alignment(alignment),
            store,
        )
    emit(
        asset,
        json_output,
        lambda: (
            f"asset {asset.asset_id}@{asset.version} ({asset.kind.value}) registered;"
            f" sha256 {asset.sha256}"
        ),
    )


def _adapter(name: str) -> DataAdapterPlugin:
    """The data adapter ``name`` names: one of the platform's, or a registered plugin's."""
    built_in = BUILTIN_ADAPTERS.get(name)
    if built_in is not None:
        return built_in()
    registered = official_plugins().data_adapters.get(name)
    if registered is None:
        raise ResourceNotFoundError(
            f"unknown data adapter {name!r}",
            details={
                "adapter": name,
                "known": [*BUILTIN_ADAPTERS, *sorted(official_plugins().data_adapters)],
            },
        )
    return registered


# ---------------------------------------------------------------------------
# Scenario compilation
# ---------------------------------------------------------------------------


@app.command("validate")
@handles_errors
def validate(
    scenario: Path = SCENARIO_FILE,
    presets: list[Path] = PRESETS,
    no_cache: bool = NO_CACHE,
    gateway_url: str | None = REMOTE_GATEWAY_URL,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Compile a scenario without running it, and say whether it is valid."""
    spec = load_scenario(scenario)
    if gateway_url is not None:
        with GatewayClient(gateway_url) as gateway:
            register_remote_presets(gateway, presets)
            response = gateway.validate(spec, no_cache=no_cache)
    else:
        try:
            with local_store(store_root, presets) as (store, executor):
                plan = executor.compile(spec, store, no_cache=no_cache)
            response = ValidateResponse(valid=True, build_plan=plan)
        except WsimError as error:  # the same answer the gateway gives: valid, and why not
            response = ValidateResponse(valid=False, error=envelope_of(error))
    emit(response, json_output, lambda: describe_validation(response))
    if not response.valid:
        raise typer.Exit(code=1)


@app.command("compile")
@handles_errors
def compile_plan(
    scenario: Path = SCENARIO_FILE,
    presets: list[Path] = PRESETS,
    no_cache: bool = NO_CACHE,
    out: Path | None = OUT,
    gateway_url: str | None = REMOTE_GATEWAY_URL,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Compile a scenario into its deterministic BuildPlan, as JSON."""
    spec = load_scenario(scenario)
    if gateway_url is not None:
        with GatewayClient(gateway_url) as gateway:
            register_remote_presets(gateway, presets)
            response = gateway.validate(spec, no_cache=no_cache)
        if not response.valid:
            emit(response, json_output, lambda: describe_validation(response))
            raise typer.Exit(code=1)
        plan = response.build_plan
    else:
        with local_store(store_root, presets) as (store, executor):
            plan = executor.compile(spec, store, no_cache=no_cache)
    text = json.dumps(jsonable(plan), indent=2, sort_keys=json_output)
    if out is not None:
        out.write_text(text + "\n", encoding="utf-8")
    else:
        typer.echo(text)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


@app.command()
@handles_errors
def run(
    scenario: Path = SCENARIO_FILE,
    presets: list[Path] = PRESETS,
    no_cache: bool = NO_CACHE,
    seed: int | None = SEED,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Compile a scenario and execute one run on this host; prints its RunManifest."""
    spec = load_scenario(scenario)
    if seed is not None:
        spec = spec.model_copy(update={"base_seed": seed})
    with local_store(store_root, presets) as (store, executor):
        manifest = executor.run_scenario(spec, store, no_cache=no_cache)
    emit(manifest, json_output, lambda: describe_run(manifest))


@app.command()
@handles_errors
def reproduce(
    run_id: str = RUN_ID,
    replay_mode: ReplayMode = REPLAY_MODE,
    gateway_url: str | None = REMOTE_GATEWAY_URL,
    idempotency_key: str | None = IDEMPOTENCY_KEY,
    no_wait: bool = NO_WAIT,
    timeout_s: float = TIMEOUT_S,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Reproduce a run from its RunManifest and archive the reproduction."""
    if gateway_url is None:
        with local_store(store_root) as (store, executor):
            manifest = executor.reproduce(run_id, store, replay_mode=replay_mode)
        emit(
            manifest,
            json_output,
            lambda: describe_run(
                manifest, note=f"reproduction of {run_id} ({replay_mode.value}): "
            ),
        )
        return
    with GatewayClient(gateway_url) as gateway:
        job, produced = follow_job(
            gateway,
            gateway.reproduce(run_id, replay_mode=replay_mode, idempotency_key=idempotency_key),
            wait=not no_wait,
            timeout_s=timeout_s,
        )
    emit({"job": job, **produced}, json_output, lambda: describe_job(job))
    exit_unless_accepted(job.status)


@app.command()
@handles_errors
def experiment(
    spec_path: Path = EXPERIMENT_FILE,
    presets: list[Path] = PRESETS,
    no_cache: bool = NO_CACHE,
    gateway_url: str | None = REMOTE_GATEWAY_URL,
    idempotency_key: str | None = IDEMPOTENCY_KEY,
    no_wait: bool = NO_WAIT,
    timeout_s: float = TIMEOUT_S,
    store_root: Path | None = STORE_ROOT,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Execute an ExperimentSpec: its whole sweep (Seam S4)."""
    spec = load_experiment(spec_path)
    if gateway_url is None:
        with local_store(store_root, presets) as (store, executor):
            report = ExperimentScheduler(executor=executor).run(spec, store, no_cache=no_cache)
        emit(report, json_output, lambda: describe_report(report))
        if report.failed:
            raise typer.Exit(code=1)
        return
    with GatewayClient(gateway_url) as gateway:
        register_remote_presets(gateway, presets)
        job, produced = follow_job(
            gateway,
            gateway.submit_experiment(
                spec,
                no_cache=no_cache,
                idempotency_key=idempotency_key,
                submitted_host=host_name(),
            ),
            wait=not no_wait,
            timeout_s=timeout_s,
        )
    emit({"job": job, **produced}, json_output, lambda: describe_job(job))
    exit_unless_accepted(job.status)


# The command is written in its own module, beside the kernels it runs; this is its name on the
# command line.
app.command("gpu-bench")(gpu_bench_command)


# ---------------------------------------------------------------------------
# Human-readable summaries
# ---------------------------------------------------------------------------


def describe_validation(response: ValidateResponse) -> str:
    if not response.valid:
        error = response.error
        assert error is not None  # an invalid response carries the error that made it invalid
        return f"invalid: {error.error_code}: {error.message}"
    plan = response.build_plan
    assert plan is not None  # a valid response carries the plan it validated
    return (
        f"valid: build plan {plan.build_plan_digest}; {len(plan.expanded_scenario.nodes)} nodes,"
        f" {len(plan.expanded_scenario.logical_links)} links,"
        f" {len(plan.materialized_irs)} materialized IR;"
        f" confidence {plan.confidence_level.value}"
    )


def describe_run(manifest: RunManifest, *, note: str = "") -> str:
    metrics = manifest.metrics_summary
    sinr = "n/a" if metrics.mean_sinr_db is None else f"{metrics.mean_sinr_db:.1f} dB"
    trace = manifest.artifact_checksums.get("packet_trace", "none")
    return (
        f"{note}run {manifest.run_id}: {manifest.runner_state.value}; delivered"
        f" {metrics.total_e2e_packets_delivered}/{metrics.total_e2e_packets_sent} packets"
        f" (e2e ratio {metrics.e2e_delivery_ratio:.3g}), mean SINR {sinr}; packet trace sha256"
        f" {trace[:16]}"
    )


def describe_report(report: Any) -> str:
    lines = [
        f"experiment {report.experiment_id}: {report.status}"
        f" ({report.succeeded}/{len(report.variants)} runs succeeded;"
        f" materialization cache {report.materialization_cache_hits} hits,"
        f" {report.materialization_cache_misses} misses)"
    ]
    lines.extend(describe_variant(variant) for variant in report.variants)
    return "\n".join(lines)


def describe_variant(variant: Any) -> str:
    if variant.run_id is not None:
        outcome = variant.run_id
    elif variant.error is not None:
        outcome = f"{variant.error.error_code}: {variant.error.message}"
    else:
        outcome = "no run"
    return f"  {variant.variant_id} seed={variant.seed} {variant.sweep_values} -> {outcome}"
