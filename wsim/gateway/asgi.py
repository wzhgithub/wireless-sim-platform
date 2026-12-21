"""A synchronous httpx transport that serves requests from an ASGI application in-process.

``httpx`` is synchronous here — the ``wsim`` CLI and :class:`~wsim.gateway.GatewayClient` block on
their requests — and its own ``ASGITransport`` only serves an ``AsyncClient``. This transport lets
a synchronous ``httpx.Client`` talk to an application directly::

    with GatewayClient(transport=ASGITransport(create_gateway_app(...))) as gateway:
        gateway.health()

The application runs on an event loop in a private thread, as ASGI requires, and each request
blocks its caller until the application has answered. Nothing crosses a socket, so there is no port
to allocate and no server to wait for: the gateway can be exercised exactly as over HTTP, without
the flakiness of a live network.

An exception the application raises is re-raised in the caller's thread. The application's lifespan
is not run: a transport serves requests, and the lifespan belongs to whoever runs the server. A
transport that is never closed cannot keep a process alive: its thread is a daemon.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

import httpx
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["ASGITransport"]


class ASGITransport(httpx.BaseTransport):
    """``httpx.BaseTransport`` served by ``app`` in this process; see the module docstring."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._loop = asyncio.new_event_loop()
        self._closed = False
        self._thread = threading.Thread(target=self._serve, name="wsim-asgi-transport", daemon=True)
        self._thread.start()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Hand ``request`` to the application on its loop and wait for the response it sends."""
        answered = _Answer()
        body = request.read()

        async def receive() -> dict[str, Any]:
            nonlocal body
            held, body = body, b""
            return {"type": "http.request", "body": held, "more_body": False}

        async def send(message: Mapping[str, Any]) -> None:
            answered.add(message)

        try:
            asyncio.run_coroutine_threadsafe(
                self._call(_scope(request), receive, send), self._loop
            ).result()
        except Exception:
            if answered.status is None:
                raise  # nothing was answered: the failure is the caller's to see
            # The application answered and then raised anyway — what ASGI does after its own 500
            # handler, so that a server can log the error. The answer is what a client receives.
        assert answered.status is not None, "the application sent no response start"
        return httpx.Response(
            answered.status,
            headers=answered.headers,
            content=bytes(answered.body),
            request=request,
        )

    async def _call(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._app(scope, receive, send)

    def _serve(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def close(self) -> None:
        """Stop the thread that runs the application."""
        if self._closed:
            return
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10.0)
        self._loop.close()


class _Answer:
    """What the application sent for one request: a status, headers, and the body."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.headers: list[tuple[bytes, bytes]] = []
        self.body = bytearray()

    def add(self, message: Mapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = int(message["status"])
            self.headers = [
                (bytes(name), bytes(value)) for name, value in message.get("headers", [])
            ]
        elif message["type"] == "http.response.body":
            self.body.extend(message.get("body", b""))


def _scope(request: httpx.Request) -> dict[str, Any]:
    """The ASGI connection scope of ``request``."""
    host, port = request.url.host, request.url.port
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": request.method,
        "scheme": request.url.scheme,
        "path": unquote(request.url.path),
        "raw_path": request.url.raw_path.split(b"?", 1)[0],
        "query_string": request.url.query,
        "root_path": "",
        "headers": [(name.lower(), value) for name, value in request.headers.raw],
        "client": ("127.0.0.1", 0),
        "server": (host, port or (443 if request.url.scheme == "https" else 80)),
    }
