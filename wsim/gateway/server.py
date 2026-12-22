"""Running the Remote Job Gateway as a live HTTPS server.

The gateway speaks HTTPS only and never falls back to plain HTTP: the caller always supplies the
certificate and key — an administrator-configured pair, or the self-signed one
:mod:`wsim.gateway.tls` generates — and uvicorn serves TLS on every connection. The certificate's
path is printed at start-up, so a client of a self-signed deployment can pass it as the
certificate authority to verify against.
"""

from __future__ import annotations

from pathlib import Path

import uvicorn
from fastapi import FastAPI

__all__ = ["DEFAULT_HOST", "DEFAULT_PORT", "serve_gateway"]

#: Where ``wsim gateway serve`` listens unless told otherwise.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def serve_gateway(
    app: FastAPI,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    log_level: str = "info",
    ssl_certfile: Path,
    ssl_keyfile: Path,
) -> None:
    """Serve ``app`` with uvicorn over HTTPS on ``host:port`` until the process is interrupted.

    ``ssl_certfile`` and ``ssl_keyfile`` are required — there is no plain-HTTP mode. The
    certificate's path is printed first, for the user to point ``WSIM_GATEWAY_CA_FILE`` at. This
    blocks the calling thread and, in the main thread, installs the signal handlers that make
    ``Ctrl-C`` a graceful shutdown (the application's lifespan then closes the service: queued
    jobs are cancelled and running ones finish).
    """
    print(f"TLS certificate: {ssl_certfile}", flush=True)
    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level=log_level,
        ssl_certfile=str(ssl_certfile),
        ssl_keyfile=str(ssl_keyfile),
    )
