"""Running the Remote Job Gateway as a live HTTP server."""

from __future__ import annotations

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
) -> None:
    """Serve ``app`` with uvicorn on ``host:port`` until the process is interrupted.

    This blocks the calling thread and, in the main thread, installs the signal handlers that
    make ``Ctrl-C`` a graceful shutdown (the application's lifespan then closes the service:
    queued jobs are cancelled and running ones finish).
    """
    uvicorn.run(app, host=host, port=port, log_level=log_level)
