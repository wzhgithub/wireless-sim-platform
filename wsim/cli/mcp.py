"""``wsim mcp`` — the Model Context Protocol (MCP) server of this host, over stdio or over HTTP.

Over stdio an MCP client runs the server as one child process of its own, on the compute host::

    WSIM_GATEWAY_TOKEN=<access token> wsim mcp serve --transport stdio

The server answers as the ``User`` the access token names — the value of ``$WSIM_GATEWAY_TOKEN``,
or the one ``--token`` gives — and refuses to run without one. Its stdin carries one JSON-RPC
message per line and its stdout one response per line; logs and diagnostics go to standard error,
and nothing but responses is written to standard output.

Over HTTP the server is one more route of the Remote Job Gateway, ``/mcp``, served with
everything else the gateway serves.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import typer

from wsim.cli.common import STORE_ROOT, handles_errors
from wsim.cli.gateway import (
    GPU_WORKER_SLOTS,
    HOST,
    MAX_JOB_WORKERS,
    PORT,
    TLS_CERTFILE,
    TLS_DIR,
    TLS_KEYFILE,
    generated_names,
)
from wsim.contracts import SchemaValidationError
from wsim.gateway import GatewayService, create_gateway_app, serve_gateway, serving_material
from wsim.gateway.client import TOKEN_ENV
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, MIN_RESPONSE_BUDGET_BYTES
from wsim.mcp.transport_stdio import serve_stdio
from wsim.scheduler.store_root import default_store_root
from wsim.store import SqliteArtifactStore

__all__ = ["mcp_app"]

mcp_app = typer.Typer(
    name="mcp",
    help="Serve the Model Context Protocol (MCP) server over stdio or HTTP.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

#: The transports ``wsim mcp serve`` speaks.
TRANSPORTS = ("stdio", "http")

# Options of the serve command. The ones it shares with ``wsim gateway serve`` are that command's
# own, so the same flag means the same thing in both; the others are defined here.
TRANSPORT: str = typer.Option(
    TRANSPORTS[0],
    "--transport",
    help=(
        "How clients reach the server: 'stdio' for a client that runs it as a child process,"
        " 'http' to serve it at /mcp of the Remote Job Gateway."
    ),
)
TOKEN: str | None = typer.Option(
    None,
    "--token",
    envvar=TOKEN_ENV,
    help=(
        "Access token naming the User every call is made as over stdio: this one, else"
        f" ${TOKEN_ENV}. Required over stdio; every request names its own User over HTTP."
    ),
)
MAX_RESPONSE_BYTES: int = typer.Option(
    DEFAULT_MAX_RESPONSE_BYTES,
    "--max-response-bytes",
    help=(
        "Largest answer to one call, in bytes of JSON: a larger one is cut back and says so."
        f" At least {MIN_RESPONSE_BUDGET_BYTES}."
    ),
)
LOG_LEVEL: str = typer.Option(
    "warning", "--log-level", help="Uvicorn log level of the gateway (HTTP only)."
)


@mcp_app.command("serve")
@handles_errors
def serve(
    transport: str = TRANSPORT,
    token: str | None = TOKEN,
    store_root: Path | None = STORE_ROOT,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    host: str = HOST,
    port: int = PORT,
    tls_certfile: Path | None = TLS_CERTFILE,
    tls_keyfile: Path | None = TLS_KEYFILE,
    tls_dir: Path | None = TLS_DIR,
    gpu_worker_slots: int = GPU_WORKER_SLOTS,
    max_job_workers: int = MAX_JOB_WORKERS,
    log_level: str = LOG_LEVEL,
) -> None:
    """Serve the MCP server: over stdio until the client closes it, over HTTP until Ctrl-C.

    Over stdio the server is run by an MCP client, which gives it the access token of the User
    every call is made as. Without one it exits with status 1, and says why on standard error;
    it never answers a call as an anonymous caller.

    Over HTTP it is the Remote Job Gateway itself, over HTTPS, serving /mcp and everything else
    the gateway serves. Every request identifies its own User, as any request to the gateway does.
    """
    if transport not in TRANSPORTS:
        raise SchemaValidationError(
            "--transport is one of "
            + ", ".join(repr(given) for given in TRANSPORTS)
            + f", not {transport!r}",
            details={"reason": "unknown_transport", "given": transport, "known": list(TRANSPORTS)},
        )
    if max_response_bytes < MIN_RESPONSE_BUDGET_BYTES:
        raise SchemaValidationError(
            f"--max-response-bytes is at least {MIN_RESPONSE_BUDGET_BYTES}, for an answer to fit,"
            f" not {max_response_bytes}",
            details={
                "reason": "budget_too_small",
                "given": max_response_bytes,
                "minimum": MIN_RESPONSE_BUDGET_BYTES,
            },
        )
    root = store_root if store_root is not None else default_store_root()
    if transport == "http":
        serve_over_http(
            root,
            host=host,
            port=port,
            tls_certfile=tls_certfile,
            tls_keyfile=tls_keyfile,
            tls_dir=tls_dir,
            gpu_worker_slots=gpu_worker_slots,
            max_job_workers=max_job_workers,
            log_level=log_level,
            max_response_bytes=max_response_bytes,
        )
        return

    _log_to_stderr()
    service = GatewayService(
        SqliteArtifactStore(root),
        gpu_worker_slots=gpu_worker_slots,
        max_job_workers=max_job_workers,
    )
    try:
        # The token is checked before anything is read, and the store is closed however serving
        # ends: on a token that names nobody, on a client that closes the connection, or on Ctrl-C.
        ended = serve_stdio(service, token=token, max_response_bytes=max_response_bytes)
    finally:
        service.close()
    if ended != 0:
        raise typer.Exit(code=ended)


def serve_over_http(
    root: Path,
    *,
    host: str,
    port: int,
    tls_certfile: Path | None,
    tls_keyfile: Path | None,
    tls_dir: Path | None,
    gpu_worker_slots: int,
    max_job_workers: int,
    log_level: str,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> None:
    """Run the Remote Job Gateway on ``root`` — with the MCP server at ``/mcp`` — until Ctrl-C.

    HTTPS only, with the certificate ``wsim gateway serve`` would serve: the one configured by
    ``--tls-certfile`` and ``--tls-keyfile``, else a self-signed one generated under ``--tls-dir``.
    """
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
        mcp_max_response_bytes=max_response_bytes,
    )
    serve_gateway(
        application,
        host=host,
        port=port,
        log_level=log_level,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
    )


def _log_to_stderr() -> None:
    """See to it that every record the root logger handles is written to standard error.

    The server's standard output carries responses and nothing else. A handler of the root logger
    aimed at standard output — one the process was configured with — is turned to standard error,
    and where the root logger has none, one is given: what the platform then logs, the traceback
    of an unexpected failure included, reaches the operator.
    """
    logging.basicConfig(stream=sys.stderr)
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout:
            handler.setStream(sys.stderr)
