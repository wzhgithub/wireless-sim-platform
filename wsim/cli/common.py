"""Shared plumbing of the ``wsim`` commands: documents, stores, output and errors.

Every command is thin for the same reason: the work is the platform's — :mod:`wsim.scheduler`
locally, :mod:`wsim.gateway` remotely — and a command only reads what the user wrote, calls it, and
prints what came back. This module holds the parts they share:

* option factories, so the same flag means the same thing everywhere (``--json``, ``--store-root``,
  ``--preset``, ``--gateway-url``);
* readers for the YAML/JSON documents a command takes (a scenario, an experiment spec, a binding
  map), each validated against the frozen contract before it is used;
* :func:`emit`: one rule for output — a summary for a person, or with ``--json`` the very model the
  platform returned, as JSON;
* :func:`handles_errors`: one rule for failure — a domain error is printed (its envelope with
  ``--json``) and the command exits 1, whatever the command.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

import typer
import yaml
from pydantic import BaseModel, ValidationError

from wsim.compiler import load_preset_file, validate_against_schema
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    ExperimentSpec,
    JobResponse,
    JobStatus,
    ReplayMode,
    ScenarioSpec,
    SchemaValidationError,
    WsimError,
)
from wsim.gateway import DEFAULT_GATEWAY_URL, TERMINAL_JOB_STATUSES, GatewayClient
from wsim.scheduler import RunExecutor, envelope_of, host_executor
from wsim.scheduler.store_root import DEFAULT_STORE_ROOT_NAME, STORE_ROOT_ENV, default_store_root
from wsim.store import SqliteArtifactStore

__all__ = [
    "EXPERIMENT_FILE",
    "GATEWAY_URL",
    "GATEWAY_URL_ENV",
    "IDEMPOTENCY_KEY",
    "JSON_OUTPUT",
    "NO_CACHE",
    "NO_WAIT",
    "PRESETS",
    "REMOTE_GATEWAY_URL",
    "REPLAY_MODE",
    "SCENARIO_FILE",
    "STORE_ROOT",
    "SUBMITTED_HOST",
    "TIMEOUT_S",
    "describe_job",
    "emit",
    "exit_unless_accepted",
    "follow_job",
    "handles_errors",
    "host_name",
    "jsonable",
    "load_alignment",
    "load_binding_map",
    "load_document",
    "load_experiment",
    "load_scenario",
    "local_store",
    "register_remote_presets",
]

#: Environment variable naming the Remote Job Gateway the remote commands talk to.
GATEWAY_URL_ENV = "WSIM_GATEWAY_URL"

_JSON_SUFFIXES = frozenset({".json"})
_YAML_SUFFIXES = frozenset({".yaml", ".yml"})


# ---------------------------------------------------------------------------
# Options — one shared definition per flag, so a flag means the same thing everywhere
# ---------------------------------------------------------------------------

#: ``--json``: print the platform's model as JSON instead of a summary.
JSON_OUTPUT: bool = typer.Option(
    False, "--json", help="Print the result as JSON instead of a summary."
)
#: ``--store-root``: where the local authoritative store is.
STORE_ROOT: Path | None = typer.Option(
    None,
    "--store-root",
    envvar=STORE_ROOT_ENV,
    help=(
        "Directory of the authoritative store (default: $WSIM_STORE_ROOT, else"
        f" ./{DEFAULT_STORE_ROOT_NAME})."
    ),
)
#: ``--preset``: a Scenario Preset bundle to register before compiling (repeatable). Absent, the
#: command receives ``None`` for it.
PRESETS: list[Path] = typer.Option(
    None,
    "--preset",
    help="Scenario Preset bundle (YAML or JSON) to register before compiling. Repeatable.",
)
#: ``--gateway-url`` on a ``wsim gateway`` command: the gateway to talk to.
GATEWAY_URL: str = typer.Option(
    DEFAULT_GATEWAY_URL,
    "--gateway-url",
    envvar=GATEWAY_URL_ENV,
    help="Base URL of the Remote Job Gateway.",
)
#: ``--gateway-url`` on a local command: do the work on a gateway instead of on this host.
#:    It is opt-in: only the flag sends work to a gateway, never the environment.
REMOTE_GATEWAY_URL: str | None = typer.Option(
    None,
    "--gateway-url",
    help="Do the work on the Remote Job Gateway at this URL instead of on this host.",
)
#: ``--no-cache``: recompute Materialized IR instead of reading the MaterializationCache.
NO_CACHE: bool = typer.Option(
    False, "--no-cache", help="Recompute Materialized IR instead of using the cache."
)
#: ``--idempotency-key``: claim a remote submission under a key.
IDEMPOTENCY_KEY: str | None = typer.Option(
    None,
    "--idempotency-key",
    help="Claim the submission under a key: resending the same payload returns the same job.",
)
#: ``--timeout``: how long to wait for a remote job.
TIMEOUT_S: float = typer.Option(3600.0, "--timeout", help="Seconds to wait for a remote job.")
#: ``--no-wait``: return a remote job as soon as it is submitted.
NO_WAIT: bool = typer.Option(
    False, "--no-wait", help="Return the remote job as soon as it is submitted."
)
#: ``--submitted-host``: the authoring host a remote job is recorded under.
SUBMITTED_HOST: str | None = typer.Option(
    None, "--submitted-host", help="Authoring host to record (default: this machine's name)."
)
#: The positional ``SCENARIO`` argument: a ``ScenarioSpec`` file.
SCENARIO_FILE: Path = typer.Argument(help="ScenarioSpec file (YAML or JSON).")
#: The positional ``EXPERIMENT`` argument: an ``ExperimentSpec`` file.
EXPERIMENT_FILE: Path = typer.Argument(help="ExperimentSpec file (YAML or JSON).")
#: ``--replay-mode``: how a run is reproduced.
REPLAY_MODE: ReplayMode = typer.Option(
    ReplayMode.ACTION_LOG_REPLAY, "--replay-mode", help="How to reproduce the run."
)


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


def load_document(path: Path) -> Any:
    """The YAML or JSON document in ``path``; anything else is a validation error."""
    suffix = path.suffix.lower()
    if suffix not in _JSON_SUFFIXES | _YAML_SUFFIXES:
        raise SchemaValidationError(
            f"unsupported document type {suffix!r} for {path}: expected .yaml, .yml or .json",
            details={"path": str(path), "reason": "unsupported_document_type"},
        )
    if not path.is_file():
        raise SchemaValidationError(
            f"file not found: {path}", details={"path": str(path), "reason": "file_not_found"}
        )
    try:
        text = path.read_text(encoding="utf-8")
        document = json.loads(text) if suffix in _JSON_SUFFIXES else yaml.safe_load(text)
    except (UnicodeDecodeError, json.JSONDecodeError, yaml.YAMLError) as error:
        raise SchemaValidationError(
            f"{path} could not be parsed: {error}",
            details={"path": str(path), "reason": "unparsable_document"},
        ) from error
    return document


def load_scenario(path: Path) -> ScenarioSpec:
    """The ``ScenarioSpec`` written in ``path``, checked against the frozen contract."""
    document = load_document(path)
    validate_against_schema(
        document, ScenarioSpec.model_json_schema(), subject=f"scenario file '{path}'"
    )
    return _model(ScenarioSpec, document, what=f"scenario file '{path}'")


def load_experiment(path: Path) -> ExperimentSpec:
    """The ``ExperimentSpec`` written in ``path``, checked against the frozen contract."""
    document = load_document(path)
    validate_against_schema(
        document, ExperimentSpec.model_json_schema(), subject=f"experiment file '{path}'"
    )
    return _model(ExperimentSpec, document, what=f"experiment file '{path}'")


def load_binding_map(source: str) -> BindingMap:
    """A ``BindingMap`` given as a JSON/YAML file path or as inline JSON."""
    return _model(BindingMap, _document_or_inline(source, "binding map"), what="binding map")


def load_alignment(source: str | None) -> DataAlignmentPolicy:
    """The ``DataAlignmentPolicy`` given as a file path or inline JSON, or the default policy."""
    if source is None:
        return DataAlignmentPolicy()
    return _model(
        DataAlignmentPolicy,
        _document_or_inline(source, "alignment policy"),
        what="alignment policy",
    )


def _document_or_inline(source: str, what: str) -> Any:
    if source.lstrip().startswith("{"):
        try:
            return json.loads(source)
        except json.JSONDecodeError as error:
            raise SchemaValidationError(
                f"the inline {what} is not valid JSON: {error}",
                details={"reason": "unparsable_document"},
            ) from error
    return load_document(Path(source))


def _model[M: BaseModel](model: type[M], document: Any, *, what: str) -> M:
    try:
        return model.model_validate(document)
    except ValidationError as error:
        described = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        )
        raise SchemaValidationError(
            f"{what} is not a valid {model.__name__}: {described}",
            details={
                "errors": [
                    {"loc": [str(part) for part in item["loc"]], "msg": item["msg"]}
                    for item in error.errors()
                ]
            },
        ) from error


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------


@contextmanager
def local_store(
    store_root: Path | None, presets: Sequence[Path] | None = None
) -> Iterator[tuple[SqliteArtifactStore, RunExecutor]]:
    """Open the local authoritative store, register ``presets`` in it, and close it afterwards."""
    store = SqliteArtifactStore(store_root if store_root is not None else default_store_root())
    with store:
        for path in presets or ():
            store.register_preset(load_preset_file(path))
        # The engine this host named, when it named one: the gateway and the command line of a
        # host run a scenario on the same engine.
        yield store, host_executor() or RunExecutor()


# ---------------------------------------------------------------------------
# Output and errors
# ---------------------------------------------------------------------------


def emit(value: Any, as_json: bool, summary: Callable[[], str]) -> None:
    """Print ``value`` as JSON, or the one-line ``summary`` a person reads."""
    if as_json:
        typer.echo(json.dumps(jsonable(value), indent=2, sort_keys=True))
    elif text := summary():
        typer.echo(text)


def jsonable(value: Any) -> Any:
    """``value`` as plain JSON data: contract models become their JSON form."""
    if isinstance(value, BaseModel):
        return jsonable(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def handles_errors[**P, R](command: Callable[P, R]) -> Callable[P, R]:
    """Make a command report a domain error and exit 1 instead of showing a traceback.

    Commands name their ``--json`` flag ``json_output``: with it the ``ErrorEnvelope`` goes to
    standard output for a script or an agent to read; without it one readable line goes to standard
    error.
    """

    @wraps(command)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return command(*args, **kwargs)
        except WsimError as error:
            envelope = envelope_of(error)
            if kwargs.get("json_output"):
                typer.echo(json.dumps(envelope.model_dump(mode="json"), indent=2, sort_keys=True))
            else:
                typer.echo(f"{envelope.error_code}: {envelope.message}", err=True)
            raise typer.Exit(code=1) from error

    return wrapper


def open_gateway(url: str) -> GatewayClient:
    """A client of the Remote Job Gateway at ``url``, trusting the deployment as the client does:
    with the certificate-authority file ``WSIM_GATEWAY_CA_FILE`` names, when it is set."""
    return GatewayClient(url)


# ---------------------------------------------------------------------------
# Remote jobs and human-readable summaries
# ---------------------------------------------------------------------------


def register_remote_presets(gateway: GatewayClient, presets: Sequence[Path] | None) -> None:
    """Register each preset bundle file on the gateway (a no-op for a known version)."""
    for path in presets or ():
        gateway.register_preset(load_preset_file(path))


def host_name() -> str:
    """The authoring host a remote submission is recorded under: this machine."""
    return socket.gethostname()


def follow_job(
    gateway: GatewayClient, job: JobResponse, *, wait: bool, timeout_s: float
) -> tuple[JobResponse, dict[str, Any]]:
    """Follow a submitted job: return it, and what it produced when it produced something.

    Without ``wait`` the job is returned as submitted. A job that archived a run yields that run's
    ``RunManifest`` under ``"run"``; an experiment job yields its report under ``"report"``.
    """
    if wait and job.status not in TERMINAL_JOB_STATUSES:
        job = gateway.wait_for_job(job.job_id, timeout_s=timeout_s)
    produced: dict[str, Any] = {}
    if "variants" in job.result:
        produced["report"] = job.result
    elif job.status is JobStatus.SUCCEEDED and "run_id" in job.result:
        produced["run"] = gateway.get_run(job.result["run_id"])
    return job, produced


def exit_unless_accepted(status: JobStatus) -> None:
    """Exit 1 when a submitted job ended badly; one still running was submitted fine."""
    if status in (JobStatus.FAILED, JobStatus.CANCELLED):
        raise typer.Exit(code=1)


def describe_job(job: JobResponse) -> str:
    """A job on a few lines: its state, its error, and what it produced."""
    lines = [
        f"job {job.job_id}: {job.status.value} ({job.job_kind.value}, target"
        f" {job.target_ref_id or '-'}), submitted from {job.submitted_host}"
    ]
    if job.error_code is not None:
        error = job.result.get("error", {})
        lines.append(f"  {job.error_code}: {error.get('message', '')}")
    if "variants" in job.result:
        lines.extend(
            f"  {item['variant_id']} seed={item['seed']} {item['sweep_values']} ->"
            f" {item['status']} {item['run_id'] or ''}"
            for item in job.result["variants"]
        )
    elif "run_id" in job.result:
        metrics = job.result.get("metrics", {})
        lines.append(
            f"  run {job.result['run_id']}: delivered"
            f" {metrics.get('total_e2e_packets_delivered')}/{metrics.get('total_e2e_packets_sent')}"
        )
    return "\n".join(lines)
