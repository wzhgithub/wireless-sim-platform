"""The MCP server over stdio: one JSON-RPC 2.0 message per line, for a client that runs the server
as a child process.

The client writes one message per line to the server's stdin and reads one response per line from
its stdout, and nothing else is ever written to stdout: a client parses every line of it. Logs go
to stderr and nowhere else — :func:`serve_stdio` turns the root logger's handlers away from stdout
while it serves, and puts them back afterwards.

The server has one caller, identified before a word of stdin is read: by the access token the
command line was given, which names a ``User`` of the gateway's store. Without a token, or with
one that names nobody, there is no connection. No call is ever answered for an anonymous caller,
and none is ever made as an administrator the server chose on the caller's behalf.

:func:`build_mcp_server` is the server that both transports serve, and every tool module of
``wsim.mcp`` registers its tools on it, once: a tool module that is not asked there is served by
neither transport. Everything here is the standard library and the rest of ``wsim``; nothing of
the Web framework is imported here.
"""

from __future__ import annotations

import codecs
import io
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum
from typing import TYPE_CHECKING, Any, TextIO

from wsim.contracts import UnauthenticatedError
from wsim.gateway.client import TOKEN_ENV
from wsim.mcp import (
    DEFAULT_MAX_RESPONSE_BYTES,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_PARSE_ERROR,
    JsonRpcProtocolError,
    McpContext,
    McpServer,
    jsonrpc_error,
    parse_jsonrpc_message,
    strict_json_text,
)
from wsim.mcp.prompts import register_builtin_prompts
from wsim.mcp.tools_compose import register_compose_tools
from wsim.mcp.tools_data import register_data_tools
from wsim.mcp.tools_exec_gpu import register_exec_gpu_tools
from wsim.mcp.tools_m3 import register_m3_tools
from wsim.mcp.tools_modeling import register_modeling_tools
from wsim.mcp.tools_scene import register_scene_tools
from wsim.mcp.tools_sim import register_sim_tools
from wsim.store.identity import UserRecord

if TYPE_CHECKING:
    from wsim.gateway.service import GatewayService

__all__ = [
    "MAX_STDIO_LINE_BYTES",
    "authenticate_stdio_token",
    "build_mcp_server",
    "is_notification_object",
    "serve_stdio",
]

#: The largest line of stdin the server keeps, in bytes of UTF-8. A longer line is answered with a
#: parse error, and of it the server holds one bounded piece at a time, so no client can make the
#: server hold a message of a size the client chooses. An HTTP body is held to the same limit.
MAX_STDIO_LINE_BYTES = 8 * 1024 * 1024

#: How many characters of stdin are read at once: one more than the limit can hold as bytes, so a
#: line past the limit is known from the piece that comes back without its newline.
_LINE_PIECE_CHARS = MAX_STDIO_LINE_BYTES + 1

#: What ``McpContext.session_id`` names the one session of a stdio connection.
STDIO_SESSION_ID = "stdio"


class _Refused(Enum):
    """A line of stdin that is answered with a parse error instead of being read as a message."""

    TOO_LONG = "line_too_long"
    NOT_UTF8 = "not_utf8"


_REFUSALS = {
    _Refused.TOO_LONG: f"a line holds at most {MAX_STDIO_LINE_BYTES} bytes of UTF-8",
    _Refused.NOT_UTF8: "a line is not UTF-8",
}


def build_mcp_server(
    *,
    name: str = "wireless-sim-platform",
    version: str = "0.1.0",
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> McpServer:
    """A new server with the 45 tools and the 4 built-in prompts registered on it.

    Each call builds a server of its own: nothing is on it that an earlier call or another
    process registered, and its tools and prompts are listed by name. Every tool module is asked
    for its tools once; as the registry refuses a second tool under a name it has, no tool is on
    the server twice, and a name two modules share is refused when the server is built. ``name``
    and ``version`` are what ``initialize`` answers as ``serverInfo``; ``max_response_bytes`` is
    the largest context budget the server honours, and must leave room for an answer.
    """
    server = McpServer(name=name, version=version, max_response_bytes=max_response_bytes)
    register_scene_tools(server)
    register_sim_tools(server)
    register_m3_tools(server)
    register_exec_gpu_tools(server)
    register_modeling_tools(server)
    register_data_tools(server)
    register_compose_tools(server)
    register_builtin_prompts(server)
    return server


def is_notification_object(raw: str | bytes) -> bool:
    """Whether ``raw`` is a JSON object that carries no ``id``, which makes it a notification.

    JSON-RPC 2.0 never answers a notification, and this server answers none whose ``params`` are
    no object either: nothing in it asks for an answer. Any other fault of the envelope makes a
    message a request gone wrong, which is answered with a null ``id``.
    """
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return False
    return isinstance(payload, dict) and "id" not in payload


def authenticate_stdio_token(service: GatewayService, token: str | None) -> UserRecord:
    """The ``User`` the access token ``token`` names — or a refusal.

    The refusal is a :class:`~wsim.contracts.UnauthenticatedError`. ``token`` is the one the
    command line was given: the value of ``$WSIM_GATEWAY_TOKEN``, or of ``--token``. A missing or
    blank token is refused, and so is one the gateway does not know, or that was revoked, or
    whose user is deactivated. The server never serves as an anonymous
    caller or as an administrator in place of the caller: with no user there is no connection.
    """
    if token is None or not token.strip():
        raise UnauthenticatedError(
            "the stdio server identifies its caller by an access token: pass --token, or set"
            f" {TOKEN_ENV}",
            details={"reason": "token_missing"},
        )
    user = service.authenticate(token=token)
    if user is None:
        raise UnauthenticatedError(
            "the access token names no active user: pass a valid --token, or set a valid"
            f" {TOKEN_ENV}",
            details={"reason": "token_rejected"},
        )
    return user


def _readable_as_utf8(stream: TextIO) -> None:
    """Make a decoder over bytes read ``stream`` as UTF-8, marking what is not UTF-8.

    A message over stdio is UTF-8 whatever encoding the locale named for the process, in which
    text of another script would be misread. A byte that is not UTF-8 is a fault of the one line
    holding it and not of the stream: the decoder keeps it as a marked character, so that line
    is refused on its own (see :func:`_lines`) and the lines after it are read whole. A stream
    that holds text already, and is no decoder over bytes, is left as it is.
    """
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8", errors="surrogateescape")


def _writable_as_utf8(stream: TextIO) -> None:
    """Put ``stream`` in UTF-8 when the host's locale gave it another encoding.

    A response is strict JSON, and its text may be in any language: to a stream of another
    encoding it could not be written at all. A stream that is no encoder over bytes is left as
    it is.
    """
    if isinstance(stream, io.TextIOWrapper) and codecs.lookup(stream.encoding).name != "utf-8":
        stream.reconfigure(encoding="utf-8")


def _line_of(line: str) -> str | _Refused:
    """One line of stdin, or why it is not read as a message.

    The line holds no more characters than the limit has bytes. A line of ASCII needs nothing
    more: a character takes at least one byte of UTF-8, and none of them can be a byte that is
    not UTF-8. Any other line is measured in bytes, which finds both a line past the limit and a
    byte that the decoder marked as not UTF-8.
    """
    if line.isascii():
        return line
    try:
        size = len(line.encode("utf-8"))
    except UnicodeEncodeError:
        return _Refused.NOT_UTF8
    return line if size <= MAX_STDIO_LINE_BYTES else _Refused.TOO_LONG


def _lines(source: TextIO) -> Iterator[str | _Refused]:
    """One string per line of ``source``, without its newline — or why a line is not kept.

    Each line is asked for with ``readline``, which returns as soon as its newline has been read
    or ``source`` is closed: a client that keeps its connection open is answered without the
    server waiting for more input or for the end of it. A line that runs past
    :data:`MAX_STDIO_LINE_BYTES` is refused whole; the rest of it is read past, one bounded piece
    at a time, so that the line after it is found and nothing of it is kept. A line that is
    refused costs none of the lines after it.
    """
    while chunk := source.readline(_LINE_PIECE_CHARS):
        if len(chunk) == _LINE_PIECE_CHARS and not chunk.endswith("\n"):
            while chunk and not chunk.endswith("\n"):  # read past it, keeping nothing of it
                chunk = source.readline(_LINE_PIECE_CHARS)
            yield _Refused.TOO_LONG
        else:
            yield _line_of(chunk.removesuffix("\n"))


def _refusal(refused: _Refused) -> dict[str, Any]:
    """The parse error a line of stdin is answered with when it is not read as a message.

    Its ``id`` is null: a line that was not read has none that can be echoed.
    """
    data: dict[str, Any] = {"reason": refused.value}
    if refused is _Refused.TOO_LONG:
        data["limit_bytes"] = MAX_STDIO_LINE_BYTES
    return jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {_REFUSALS[refused]}", data)


@contextmanager
def _logs_off_stdout(sink: TextIO, errors: TextIO) -> Iterator[None]:
    """While the block runs, no handler of the root logger writes to ``sink``.

    Each one whose stream is the server's stdout is turned to ``errors``, so that a log reaches
    stderr and nowhere else, and is turned back when the block ends, however it ends. Only what
    the root logger held when the block began is turned: a process that logs to stdout is one
    that was configured to, before the server was called.
    """
    root = logging.getLogger()
    moved: list[tuple[logging.StreamHandler[Any], Any]] = []
    if errors is not sink:
        for handler in root.handlers:
            if isinstance(handler, logging.StreamHandler) and handler.stream is sink:
                moved.append((handler, handler.stream))
                handler.stream = errors
    try:
        yield
    finally:
        for handler, stream in moved:
            handler.stream = stream


def serve_stdio(
    service: GatewayService,
    *,
    token: str | None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    server: McpServer | None = None,
) -> int:
    """Serve ``service`` over stdio until ``stdin`` is closed; return ``0`` when it ended there.

    The caller is identified first, by :func:`authenticate_stdio_token`: before a word of stdin
    is read and before anything is written. From then on each line of ``stdin`` (``sys.stdin``
    unless one is given) is one JSON-RPC 2.0 message, read as UTF-8, and each response is one
    line of strict JSON on ``stdout`` (``sys.stdout`` unless one is given), closed by a newline
    and flushed at once. Each line is answered as soon as it has arrived, while the connection
    stays open: the server waits neither for more input nor for the end of it. A notification is
    never answered, an empty line is not a message, and a line that is not one well-formed
    message is answered with the matching JSON-RPC error; the connection goes on after each of
    them, after a line past :data:`MAX_STDIO_LINE_BYTES`, and after one that is not UTF-8.

    Every message is dispatched to ``server`` — :func:`build_mcp_server` builds one when none is
    given — with a context of the authenticated caller and ``max_response_bytes``. While the
    server runs, a handler of the root logger aimed at ``stdout`` writes to ``stderr``
    (``sys.stderr`` unless one is given): nothing but responses reaches ``stdout``.

    ``1`` is returned, and the reason logged, when a pipe to the caller can no longer be read or
    written: a caller that has gone takes the connection with it.
    """
    actor = authenticate_stdio_token(service, token)
    source = sys.stdin if stdin is None else stdin
    sink = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    mcp = build_mcp_server(max_response_bytes=max_response_bytes) if server is None else server
    _readable_as_utf8(source)
    _writable_as_utf8(sink)

    def answer(text: str) -> dict[str, Any] | None:
        """The response to one message, or ``None`` when the message is not to be answered."""
        try:
            message = parse_jsonrpc_message(text)
        except JsonRpcProtocolError as fault:
            if fault.code == JSONRPC_INVALID_PARAMS and is_notification_object(text):
                return None
            return jsonrpc_error(fault.req_id, fault.code, fault.message, fault.data)
        context = McpContext(
            service=service,
            actor=actor,
            max_response_bytes=max_response_bytes,
            session_id=STDIO_SESSION_ID,
        )
        return mcp.handle_message(context, message)

    with _logs_off_stdout(sink, errors):
        try:
            for item in _lines(source):
                response: dict[str, Any] | None
                if isinstance(item, _Refused):
                    response = _refusal(item)
                elif item.strip():
                    response = answer(item)
                else:
                    continue
                if response is not None:
                    sink.write(strict_json_text(response) + "\n")
                    sink.flush()
        except OSError as error:
            logging.getLogger(__name__).warning("the stdio connection ended: %s", error)
            return 1
    return 0
