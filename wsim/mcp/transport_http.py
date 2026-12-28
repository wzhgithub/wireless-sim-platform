"""The MCP server over Streamable HTTP, at ``/mcp`` of the Remote Job Gateway.

One path stands for the whole transport, ``/mcp``, at the root of the origin where the Web
Console is served. ``POST`` carries one JSON-RPC 2.0 message, ``DELETE`` ends a session, and
``GET`` opens nothing: this server sends no message of its own, and says which methods it serves.

Every request is identified first, the way every request to the gateway is — by an access token,
or by the session cookie of the Web Console. A request that names nobody is a 401; one that
relies on the cookie to change something without the header only the console's own pages send is
a 403. Nothing a request says of itself decides who is calling or what it may use: the user comes
from the credentials alone, and a session named by the ``Mcp-Session-Id`` header is served only
to the user who opened it. To anyone else it is not registered, exactly as an id that was never
issued is not, and the answer says as much about it: nothing.

The sessions belong to the router that opened them, and to no other: a second router over the
same gateway knows nothing of them, and no more than ``max_sessions`` of them are kept, the oldest
giving way to a new one. The module keeps no state of its own.
"""

from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from wsim.contracts import ResourceNotFoundError, SchemaValidationError
from wsim.gateway.route_identity import identified_user
from wsim.gateway.service import GatewayService
from wsim.mcp import (
    DEFAULT_MAX_RESPONSE_BYTES,
    JSONRPC_INVALID_PARAMS,
    JsonRpcProtocolError,
    McpContext,
    McpServer,
    jsonrpc_error,
    negotiate_protocol_version,
    parse_jsonrpc_message,
    strict_json_text,
)
from wsim.mcp.transport_stdio import build_mcp_server, is_notification_object
from wsim.store.identity import UserRecord

__all__ = ["MAX_MCP_REQUEST_BYTES", "SESSION_HEADER", "mcp_router"]

#: The largest body of a ``POST /mcp`` the server reads. A larger one is refused whole: one that
#: announces more by ``Content-Length`` before a byte of it is read, and one that does not
#: announce its size as soon as it is past the limit. A line of stdin is held to the same limit.
MAX_MCP_REQUEST_BYTES = 8 * 1024 * 1024

#: The header a session travels in: assigned by the answer to ``initialize``, sent back with every
#: later request of that session.
SESSION_HEADER = "Mcp-Session-Id"

#: How many sessions a router keeps at once unless told otherwise.
DEFAULT_MAX_SESSIONS = 1024

#: What ``GET /mcp`` says may be asked of the path instead of it.
ALLOWED_METHODS = "POST, DELETE"


@dataclass(frozen=True)
class _McpSession:
    """One MCP session: who opened it, and in which protocol version."""

    session_id: str
    owner_user_id: str
    protocol_version: str


async def _request_body(request: Request) -> bytes:
    """The body of ``request``, which holds at most :data:`MAX_MCP_REQUEST_BYTES` bytes.

    A larger one is refused with 400 before any of it is parsed, however its size became known.
    """
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_MCP_REQUEST_BYTES:
        raise SchemaValidationError(
            f"a message holds at most {MAX_MCP_REQUEST_BYTES} bytes and this one announces"
            f" {declared}; it is refused whole, before any of it is read",
            details={
                "reason": "too_many_bytes",
                "limit_bytes": MAX_MCP_REQUEST_BYTES,
                "size_bytes": int(declared),
            },
        )
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_MCP_REQUEST_BYTES:
            raise SchemaValidationError(
                f"a message holds at most {MAX_MCP_REQUEST_BYTES} bytes and this one is larger;"
                " it is refused whole, before any of it is read",
                details={"reason": "too_many_bytes", "limit_bytes": MAX_MCP_REQUEST_BYTES},
            )
    return bytes(body)


def _accepted(session: _McpSession | None) -> Response:
    """The answer to a notification: it was taken in, and nothing is said back."""
    return Response(status_code=202, headers=_session_headers(session))


def _carrying(response: dict[str, Any], session: _McpSession | None) -> Response:
    """One JSON-RPC response as the body of a 200, in the session the request was made in."""
    return Response(
        content=strict_json_text(response),
        media_type="application/json",
        headers=_session_headers(session),
    )


def _session_headers(session: _McpSession | None) -> dict[str, str] | None:
    """The ``Mcp-Session-Id`` header of the answer to a request made inside ``session``."""
    if session is None:
        return None
    return {SESSION_HEADER: session.session_id}


def mcp_router(
    service: GatewayService,
    *,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
    server: McpServer | None = None,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    max_sessions: int = DEFAULT_MAX_SESSIONS,
) -> APIRouter:
    """The Streamable HTTP transport of the MCP server, as a router mounted at the root.

    ``resolve_user`` and ``bearer_token`` read a request's credentials as the application mounting
    the router reads them (see :func:`wsim.gateway.route_identity.identified_user`).
    ``server`` is the server that answers: one with every tool and prompt is built when none is
    given. ``max_sessions`` is how many sessions this router keeps at once.
    """
    if max_sessions < 1:
        raise ValueError(f"max_sessions must be at least 1 to keep a session, got {max_sessions}")
    mcp = build_mcp_server(max_response_bytes=max_response_bytes) if server is None else server
    sessions: OrderedDict[str, _McpSession] = OrderedDict()
    lock = threading.Lock()

    def not_registered(session_id: str) -> ResourceNotFoundError:
        """The one refusal for a session the caller may not use, whoever owns it."""
        return ResourceNotFoundError(
            f"mcp session {session_id!r} is not registered", details={"session_id": session_id}
        )

    def session_of(session_id: str, actor: UserRecord, *, ending: bool = False) -> _McpSession:
        """The session ``session_id`` names, as ``actor`` owns it — or not found (404).

        The lookup, the check of the owner and — with ``ending`` — the removal are one step under
        the lock: a session is ended only by the check that found it, and only by its owner.
        """
        with lock:
            session = sessions.get(session_id)
            if session is None:
                raise not_registered(session_id)
            if session.owner_user_id != actor.user_id:
                raise not_registered(session_id)
            if ending:
                del sessions[session_id]
            return session

    def open_session(actor: UserRecord, protocol_version: str) -> _McpSession:
        """A new session for ``actor``, in a store that gives up its oldest session when full."""
        with lock:
            session_id = secrets.token_urlsafe(24)
            while session_id in sessions:  # opaque, and never the id of a session still held
                session_id = secrets.token_urlsafe(24)
            session = _McpSession(session_id, actor.user_id, protocol_version)
            sessions[session_id] = session
            if len(sessions) > max_sessions:
                sessions.popitem(last=False)
            return session

    def named_session(request: Request, actor: UserRecord) -> _McpSession | None:
        """The session the request names by header, checked against ``actor``; ``None`` if none."""
        session_id = request.headers.get(SESSION_HEADER)
        return None if session_id is None else session_of(session_id, actor)

    router = APIRouter()

    @router.post("/mcp", summary="One message of the MCP server, over Streamable HTTP")
    async def post_mcp(request: Request) -> Response:
        """One JSON-RPC 2.0 message. ``initialize`` opens a session and is answered with its
        ``Mcp-Session-Id``; a notification is answered with 202 and an empty body."""
        actor = identified_user(request, resolve_user, bearer_token)
        raw = await _request_body(request)
        try:
            message = parse_jsonrpc_message(raw)
        except JsonRpcProtocolError as fault:
            if fault.code == JSONRPC_INVALID_PARAMS and is_notification_object(raw):
                # A notification with malformed params is not answered, as any notification is
                # not; the session it names is still looked for, since nothing else here will be.
                return _accepted(named_session(request, actor))
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(fault.req_id, fault.code, fault.message, fault.data),
            )
        is_initialize = message["method"] == "initialize"
        session = None if is_initialize else named_session(request, actor)
        context = McpContext(
            service=service,
            actor=actor,
            max_response_bytes=max_response_bytes,
            session_id=None if session is None else session.session_id,
        )
        # A tool may run for as long as a job does: it is not run on the event loop, which goes
        # on answering every other request of the gateway meanwhile.
        response = await run_in_threadpool(mcp.handle_message, context, message)
        if response is None:
            return _accepted(session)
        if is_initialize:
            protocol_version = negotiate_protocol_version(
                message.get("params", {}).get("protocolVersion")
            )
            session = open_session(actor, protocol_version)
        return _carrying(response, session)

    @router.get("/mcp", summary="Nothing to open: the MCP server sends no message of its own")
    async def get_mcp(request: Request) -> Response:
        """No stream is opened: a 405 that names the methods the path does serve."""
        actor = identified_user(request, resolve_user, bearer_token)
        named_session(request, actor)
        return Response(status_code=405, headers={"Allow": ALLOWED_METHODS})

    @router.delete("/mcp", summary="End an MCP session")
    async def delete_mcp(request: Request) -> Response:
        """End the session the ``Mcp-Session-Id`` header names, which only its owner may."""
        actor = identified_user(request, resolve_user, bearer_token)
        session_id = request.headers.get(SESSION_HEADER)
        if session_id is None or not session_id.strip():
            raise SchemaValidationError(
                "DELETE /mcp ends the session its Mcp-Session-Id header names, and this request"
                " names none",
                details={"reason": "session_id_missing", "header": SESSION_HEADER},
            )
        session_of(session_id, actor, ending=True)
        return Response(status_code=204)

    return router
