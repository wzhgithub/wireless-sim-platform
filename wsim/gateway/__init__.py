"""Remote Job Gateway & CLI seam (Seam S5): the compute host's authority, and its client.

Public seams
------------
* :func:`create_gateway_app` — the gateway as a FastAPI application serving ``/api/v1/*``:
  health, capabilities, presets, validation, idempotent job submission with background
  execution, run manifests and metrics, and reproduction.
* :class:`GatewayService` — the behaviour behind those routes as plain method calls over the
  single authoritative ``SqliteArtifactStore``.
* :class:`GatewayClient` — the typed client of that API for the authoring host (DGX Spark), over
  HTTP or an injected ``httpx`` transport, raising the gateway's typed errors locally.
* :class:`ASGITransport` — a synchronous ``httpx`` transport served by the application in-process.
* :func:`serve_gateway` — run the application with uvicorn.
* :class:`HostGpuSlots` — the host's GPU inference slots, shared by every job's pool.

Errors cross the boundary intact: a route answers every failure with the frozen
``ErrorEnvelope`` at the exact HTTP status of the domain error, and the client turns such an
envelope back into that domain error.
"""

from wsim.gateway.app import API_PREFIX, create_gateway_app
from wsim.gateway.asgi import ASGITransport
from wsim.gateway.client import (
    DEFAULT_GATEWAY_URL,
    TERMINAL_JOB_STATUSES,
    GatewayClient,
    GatewayUnreachableError,
    GatewayWaitTimeoutError,
)
from wsim.gateway.compute import HostGpuSlots, HostMultiplexedPool
from wsim.gateway.server import DEFAULT_HOST, DEFAULT_PORT, serve_gateway
from wsim.gateway.service import GatewayService

__all__ = [
    "API_PREFIX",
    "ASGITransport",
    "DEFAULT_GATEWAY_URL",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "TERMINAL_JOB_STATUSES",
    "GatewayClient",
    "GatewayService",
    "GatewayUnreachableError",
    "GatewayWaitTimeoutError",
    "HostGpuSlots",
    "HostMultiplexedPool",
    "create_gateway_app",
    "serve_gateway",
]
