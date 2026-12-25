"""The ``/api/v1/realtime/*`` routes: how a ``Live Site`` reaches the platform while it runs.

A collector reports what happens at a site as ``Realtime Events`` in ``Realtime Event Batches``
(the Real-Time Event IDL v1, ADR-0013). They enter through three routes here, and all three lead
to the one door of ``wsim.realtime.RealtimeIngestService``, which binds each event to a node of a
scenario and marks it live, stale, future or rejected::

    POST /api/v1/realtime/streams/{stream_id}/events            a batch pushed over HTTP
    WS   /api/v1/realtime/streams/{stream_id}/ingest            batches pushed over a WebSocket
    POST /api/v1/realtime/pollers                               the gateway fetches on a period

and are read back through::

    GET  /api/v1/realtime/streams  ·  POST /api/v1/realtime/streams
    GET  /api/v1/realtime/streams/{stream_id}
    GET  /api/v1/realtime/streams/{stream_id}/snapshot
    GET  /api/v1/realtime/streams/{stream_id}/events?limit=…
    WS   /api/v1/realtime/streams/{stream_id}/subscribe         events as they arrive
    GET  /api/v1/realtime/pollers  ·  DELETE /api/v1/realtime/pollers/{poller_id}

Isolation
---------
A stream belongs to the user who configured it. Before anything is served for a stream — a
snapshot, its events, a push, or a WebSocket — the gateway reads the stream *as the asking user*;
a stream that is another user's, or that does not exist, is not found (404), and nothing is read
from it or written to it. A WebSocket cannot answer with a status once accepted, so it is refused
before it is accepted: the handshake itself is answered with the 401, 403 or 404.

Pollers
-------
Only an Administrator may set up a poller, since a poller makes the gateway send requests to an
address; anyone else is refused (403). Every address is checked first with
``wsim.realtime.validate_poller_url`` — the loopback, a private network, a link-local address and
a host that cannot be resolved are refused (400), and nothing is stored. A poller's headers carry
secrets: an answer names the headers and never says what they hold, and neither does the audit
record of its creation.

Pushes
------
A push over HTTP is a JSON batch as the IDL defines it, a JSON array of events, one event, or
NDJSON — one event a line. A push holds at most 5,000 events and 8 MiB; a larger one is refused
whole (400). Within a push every event stands alone: a malformed one is refused on its own and
counted as ``rejected``, and the events around it are taken in.
"""

import contextlib
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, WebSocket
from fastapi.responses import JSONResponse

from wsim.contracts import (
    ErrorEnvelope,
    ForbiddenError,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
)
from wsim.contracts.errors import UnauthenticatedError
from wsim.contracts.gateway_api import (
    RealtimePollerCreateRequest,
    RealtimePollerListResponse,
    RealtimePollerResponse,
    RealtimeStreamListResponse,
    RealtimeStreamResponse,
    RealtimeStreamUpsertRequest,
)
from wsim.contracts.realtime import MAX_EVENTS_PER_BATCH, RealtimeStreamSnapshot
from wsim.gateway import identity
from wsim.gateway.route_identity import NO_CREDENTIALS, identified_user
from wsim.gateway.service import GatewayService
from wsim.realtime import MAX_INGEST_BYTES, validate_poller_url
from wsim.store.identity import UserRecord

__all__ = ["realtime_router"]

#: Close codes of a WebSocket refused before it is accepted, where the handshake cannot be answered
#: with a status: four thousand plus the status it stands for.
WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_NOT_FOUND = 4404


def realtime_router(
    service: GatewayService,
    *,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
) -> APIRouter:
    """The realtime routes over ``service`` (see the module docstring)."""
    router = APIRouter(prefix="/api/v1/realtime")

    def identified(request: Request) -> UserRecord:
        return identified_user(request, resolve_user, bearer_token)

    def administrator(request: Request) -> UserRecord:
        """The request's identified user, when they are an Administrator; else the 403.

        Setting up or removing a poller makes the gateway send requests to an address, so a
        refused attempt to do either is written down before it is refused.
        """
        user = identified(request)
        if not user.is_admin:
            if request.method != "GET":
                service.record_audit(
                    user.user_id,
                    "realtime_pollers",
                    identity.OUTCOME_FAILURE,
                    {"reason": "administrator_required"},
                )
            raise ForbiddenError(
                "only an Administrator may set up a poller, which makes the gateway fetch from an"
                " address",
                details={"reason": "administrators_only"},
            )
        return user

    Actor = Annotated[UserRecord, Depends(identified)]
    Administrator = Annotated[UserRecord, Depends(administrator)]

    # -- streams -----------------------------------------------------------------------

    @router.get(
        "/streams",
        response_model=RealtimeStreamListResponse,
        summary="Realtime streams the user may read",
    )
    def list_streams(actor: Actor) -> RealtimeStreamListResponse:
        return RealtimeStreamListResponse(
            streams=[
                _stream_response(item) for item in service.realtime_store.list_streams(viewer=actor)
            ]
        )

    @router.post(
        "/streams",
        response_model=RealtimeStreamResponse,
        status_code=201,
        summary="Configure a realtime stream",
    )
    def save_stream(actor: Actor, body: RealtimeStreamUpsertRequest) -> RealtimeStreamResponse:
        """Configure a stream: its ``Binding Map`` and how long an event stays current. A stream
        that exists is written again for whoever may read it; one that is another user's is not
        found (404) and is not written."""
        return _stream_response(service.realtime_store.save_stream(body.config, viewer=actor))

    @router.get(
        "/streams/{stream_id}", response_model=RealtimeStreamResponse, summary="A realtime stream"
    )
    def get_stream(stream_id: str, actor: Actor) -> RealtimeStreamResponse:
        return _stream_response(_stream(service, stream_id, actor))

    @router.post(
        "/streams/{stream_id}/events",
        response_model=Any,
        status_code=200,
        summary="Push a batch of events: JSON, a JSON array, one event, or NDJSON",
    )
    async def push_events(stream_id: str, request: Request, actor: Actor) -> Any:
        """The stream is read as the asking user first; one that is not theirs is not found and
        nothing of the push is taken in. A push of more than 8 MiB or 5,000 events is refused
        whole."""
        stream = _stream(service, stream_id, actor)
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_INGEST_BYTES:
            raise SchemaValidationError(
                f"a push holds at most {MAX_INGEST_BYTES} bytes and this one announces {declared};"
                " it is refused whole, before any event is read",
                details={
                    "reason": "too_many_bytes",
                    "limit_bytes": MAX_INGEST_BYTES,
                    "size_bytes": int(declared),
                },
            )
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_INGEST_BYTES:
                raise SchemaValidationError(
                    f"a push holds at most {MAX_INGEST_BYTES} bytes and this one is larger; it is"
                    " refused whole, before any event is read",
                    details={"reason": "too_many_bytes", "limit_bytes": MAX_INGEST_BYTES},
                )
        # Where the events are said to come from is the push's own word when it says it (a batch
        # envelope's ``source_kind``), and the stream's otherwise.
        return service.realtime.ingest_ndjson(
            stream_id, bytes(body), source_kind=stream.config.source_kind
        )

    @router.get(
        "/streams/{stream_id}/snapshot",
        response_model=RealtimeStreamSnapshot,
        summary="A stream as it stands: its entities, counts and last event",
    )
    def stream_snapshot(stream_id: str, actor: Actor) -> RealtimeStreamSnapshot:
        _stream(service, stream_id, actor)
        return service.realtime.snapshot(stream_id)

    @router.get(
        "/streams/{stream_id}/events",
        response_model=list[Any],
        summary="The newest events a stream took in, oldest first",
    )
    def stream_events(
        stream_id: str, actor: Actor, limit: int = Query(default=100, ge=1, le=MAX_EVENTS_PER_BATCH)
    ) -> list[dict[str, Any]]:
        _stream(service, stream_id, actor)
        return [
            record.model_dump(mode="json")
            for record in service.realtime.recent_events(stream_id, limit)
        ]

    @router.get(
        "/streams/{stream_id}/rejections",
        response_model=list[Any],
        summary="The newest events a stream refused, each with its reason",
    )
    def stream_rejections(
        stream_id: str, actor: Actor, limit: int = Query(default=100, ge=1, le=MAX_EVENTS_PER_BATCH)
    ) -> list[dict[str, Any]]:
        _stream(service, stream_id, actor)
        return [
            item.model_dump(mode="json")
            for item in service.realtime.recent_rejections(stream_id, limit)
        ]

    # -- the two WebSockets --------------------------------------------------------------

    @router.websocket("/streams/{stream_id}/ingest")
    async def ingest_socket(websocket: WebSocket) -> None:
        """A collector pushes batches; each is answered with what the platform made of it."""
        stream = await _admit(websocket, service, resolve_user)
        if stream is None:
            return
        await websocket.accept()
        try:
            while True:
                text = await websocket.receive_text()
                if len(text.encode("utf-8")) > MAX_INGEST_BYTES:
                    await websocket.send_text(_refused_push(MAX_INGEST_BYTES))
                    continue
                try:
                    result = service.realtime.ingest_ndjson(
                        stream.config.stream_id,
                        text.encode("utf-8"),
                        source_kind=stream.config.source_kind,
                    )
                except WsimError as error:
                    await websocket.send_text(_envelope_of(error))
                    continue
                await websocket.send_text(result.model_dump_json())
        except Exception:  # the collector went away: a WebSocket ends, it does not fail
            await _close(websocket)

    @router.websocket("/streams/{stream_id}/subscribe")
    async def subscribe_socket(websocket: WebSocket) -> None:
        """The events of a stream as they arrive, until the reader goes away."""
        stream = await _admit(websocket, service, resolve_user)
        if stream is None:
            return
        await websocket.accept()
        subscription = service.realtime.broker.subscribe(stream.config.stream_id)
        try:
            while True:
                record = await subscription.recv()
                await websocket.send_text(record.model_dump_json())
        except Exception:  # noqa: BLE001 - a reader that goes away ends the socket; it is no failure
            pass
        finally:
            subscription.close()

    # -- pollers --------------------------------------------------------------------------

    @router.get(
        "/pollers", response_model=RealtimePollerListResponse, summary="Pollers (administrator)"
    )
    def list_pollers(actor: Administrator) -> RealtimePollerListResponse:
        return RealtimePollerListResponse(
            pollers=[
                _poller_response(item) for item in service.realtime_store.list_pollers(viewer=actor)
            ]
        )

    @router.post(
        "/pollers",
        response_model=RealtimePollerResponse,
        status_code=201,
        summary="Set up a poller (administrator)",
    )
    def save_poller(
        actor: Administrator, body: RealtimePollerCreateRequest
    ) -> RealtimePollerResponse:
        """The address is checked for a public host before anything is stored: the loopback, a
        private network, a link-local address or a host that cannot be resolved is refused (400)."""
        config = body.config
        validate_poller_url(config.url)
        _stream(service, config.stream_id, actor)
        stored = service.realtime_store.save_poller(config, viewer=actor)
        service.pollers.start()
        # The headers carry secrets: the record names them and says nothing of what they hold.
        service.record_audit(
            actor.user_id,
            "realtime_pollers",
            identity.OUTCOME_SUCCESS,
            {
                "poller_id": stored.poller_id,
                "stream_id": stored.stream_id,
                "header_names": list(stored.header_names),
            },
        )
        return _poller_response(stored)

    @router.delete(
        "/pollers/{poller_id}",
        response_model=RealtimePollerResponse,
        summary="Remove a poller (administrator)",
    )
    def delete_poller(poller_id: str, actor: Administrator) -> RealtimePollerResponse:
        """Remove a poller. The stream it fetched for stays configured; its headers are forgotten
        with it and the record of the removal does not name them."""
        stored = service.realtime_store.get_poller(poller_id, viewer=actor)
        service.realtime_store.delete_poller(poller_id, viewer=actor)
        service.record_audit(
            actor.user_id,
            "realtime_pollers",
            identity.OUTCOME_SUCCESS,
            {"poller_id": poller_id, "stream_id": stored.stream_id, "removed": True},
        )
        return _poller_response(stored)

    return router


# ---------------------------------------------------------------------------
# Pieces of the routes
# ---------------------------------------------------------------------------


def _stream(service: Any, stream_id: str, actor: UserRecord) -> Any:
    """The stream ``stream_id`` as ``actor`` may read it — or not found (404).

    Every route that serves a stream's data goes through here first, so that another user's stream
    is indistinguishable from one that does not exist.
    """
    return service.realtime_store.get_stream(stream_id, viewer=actor)


def _stream_response(stored: Any) -> RealtimeStreamResponse:
    return RealtimeStreamResponse(
        config=stored.config, created_at=stored.created_at, updated_at=stored.updated_at
    )


def _poller_response(stored: Any) -> RealtimePollerResponse:
    return RealtimePollerResponse(
        poller_id=stored.poller_id,
        stream_id=stored.stream_id,
        url=stored.url,
        poll_interval_ms=stored.poll_interval_ms,
        timeout_ms=stored.timeout_ms,
        header_names=list(stored.header_names),
        enabled=stored.enabled,
        created_at=stored.created_at,
        updated_at=stored.updated_at,
    )


async def _admit(
    websocket: WebSocket, service: Any, resolve_user: Callable[[Request], UserRecord | None]
) -> Any | None:
    """Read the credentials of a WebSocket's handshake and the stream it names, before accepting.

    A handshake without credentials is refused with 401; one to another user's stream, or to a
    stream that does not exist, with 404. The refusal is the handshake's answer where the server
    can answer it with one, and a close code where it cannot.
    """
    # The application reads credentials from an HTTP request; a WebSocket's handshake has the
    # same headers and cookies, read here as such.
    request = Request({**websocket.scope, "type": "http"})
    user = resolve_user(request)
    if user is None:
        await _refuse_socket(
            websocket,
            401,
            WS_CLOSE_UNAUTHENTICATED,
            UnauthenticatedError(NO_CREDENTIALS, details={"reason": "no_credentials"}),
        )
        return None
    try:
        stream = _stream(service, websocket.path_params["stream_id"], user)
    except ResourceNotFoundError as error:
        await _refuse_socket(websocket, 404, WS_CLOSE_NOT_FOUND, error)
        return None
    except WsimError as error:
        await _refuse_socket(websocket, error.http_status, WS_CLOSE_FORBIDDEN, error)
        return None
    return stream


async def _refuse_socket(
    websocket: WebSocket, status: int, close_code: int, error: WsimError
) -> None:
    """Refuse a WebSocket before accepting it: as the status of its handshake where the server
    supports that, and as a close code where it does not."""
    answer = JSONResponse(
        status_code=status,
        content=ErrorEnvelope(
            error_code=error.error_code, message=error.message, details=error.details
        ).model_dump(),
    )
    if "websocket.http.response" in websocket.scope.get("extensions", {}):
        await websocket.send_denial_response(answer)
        return
    await websocket.close(code=close_code, reason=error.message[:120])


async def _close(websocket: WebSocket) -> None:
    # A socket that is already gone cannot be closed, and that is no failure.
    with contextlib.suppress(Exception):
        await websocket.close(code=1000)


def _envelope_of(error: WsimError) -> str:
    return ErrorEnvelope(
        error_code=error.error_code, message=error.message, details=error.details
    ).model_dump_json()


def _refused_push(limit: int) -> str:
    return _envelope_of(
        SchemaValidationError(
            f"a push holds at most {limit} bytes and this one is larger; it is refused whole",
            details={"reason": "too_many_bytes", "limit_bytes": limit},
        )
    )
