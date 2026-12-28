"""The MCP server: the tools and prompts one server holds, behind a JSON-RPC 2.0 dispatcher.

Every registry belongs to one :class:`McpServer`; the module holds none. A second server, or
a second process, starts with nothing registered, and nothing one caller sends is kept from
one message to the next.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from wsim.contracts import UnauthenticatedError, WsimError
from wsim.mcp.protocol import (
    DEFAULT_MAX_RESPONSE_BYTES,
    INTERNAL_ERROR_CODE,
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_METHOD_NOT_FOUND,
    MIN_RESPONSE_BUDGET_BYTES,
    JsonRpcProtocolError,
    format_tool_error,
    jsonrpc_error,
    jsonrpc_result,
    negotiate_protocol_version,
    strict_json_text,
    to_json_safe,
    truncate_for_context,
    validate_jsonrpc_request,
)
from wsim.store.identity import UserRecord


@dataclass(frozen=True)
class McpContext:
    """Everything one message is handled with: who sent it, and what the answer may cost.

    A transport builds one per message, after it has identified the caller. ``actor`` is the
    account the gateway authenticated and is never ``None``: a transport that cannot identify
    a caller refuses the connection instead of building a context.

    ``service`` is the gateway service the tools call. ``max_response_bytes`` is the context
    budget of this caller, which must leave room for an answer, and ``session_id`` names the
    transport's session when it has one.
    """

    service: Any
    actor: UserRecord
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    session_id: str | None = None

    def __post_init__(self) -> None:
        if self.max_response_bytes < MIN_RESPONSE_BUDGET_BYTES:
            raise ValueError(
                f"max_response_bytes must be at least {MIN_RESPONSE_BUDGET_BYTES} for an answer"
                f" to fit, got {self.max_response_bytes}"
            )


@dataclass(frozen=True)
class ToolSpec:
    """One tool as a client sees it in ``tools/list``, and the function that carries it out.

    ``handler`` receives the context of the call and the arguments the client sent. It may
    return anything :func:`wsim.mcp.protocol.to_json_safe` accepts, and signals a failure the
    caller should see by raising a ``WsimError``.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[McpContext, dict[str, Any]], Any]
    annotations: dict[str, Any] | None = None


@dataclass(frozen=True)
class PromptSpec:
    """One prompt: its arguments as a client sees them, and the function that renders it.

    Each entry of ``arguments`` is an MCP prompt argument: a ``name``, with an optional
    ``description`` and ``required``. ``render`` receives the arguments the client sent, all
    of them text, and returns the prompt's messages.
    """

    name: str
    description: str
    arguments: tuple[dict[str, Any], ...]
    render: Callable[[dict[str, str]], list[dict[str, Any]]]


def _require_name(name: Any, kind: str) -> None:
    """Refuse a name that is empty or not text, before anything is registered under it."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"a {kind} name must be a non-empty string, got {name!r}")


def _invalid_params(reason: str) -> JsonRpcProtocolError:
    return JsonRpcProtocolError(JSONRPC_INVALID_PARAMS, f"Invalid params: {reason}")


def _tool_result(payload: dict[str, Any], *, is_error: bool) -> dict[str, Any]:
    """A ``tools/call`` result: the payload as text for a model to read and as data to parse."""
    return {
        "content": [{"type": "text", "text": strict_json_text(payload)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def _unreportable() -> dict[str, Any]:
    """The payload for a failure whose own error could not be encoded. It fits any budget."""
    return {
        "error_code": INTERNAL_ERROR_CODE,
        "message": "the tool failed, and its error could not be encoded",
        "http_status": 500,
        "details": {},
        "hint": "report the failure to the platform administrator",
    }


class McpServer:
    """One MCP server: its tools and prompts, and the dispatcher that serves them.

    The registries are this instance's alone, and are read in a fixed order, so two servers
    never see each other's tools and the same server always lists its tools in the same
    order. :meth:`handle_message` answers every request and raises for none: a malformed or
    hostile message, a tool that fails and a result too large to send each come back as a
    response the client can read. Only the exceptions that end a process — ``KeyboardInterrupt``
    and ``SystemExit`` among them — pass through it.

    ``max_response_bytes`` is the largest context budget this server honours, whatever a
    context asks for: a caller's budget is the smaller of its own and this one.
    """

    def __init__(
        self,
        name: str = "wireless-sim-platform",
        version: str = "0.1.0",
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        if max_response_bytes < MIN_RESPONSE_BUDGET_BYTES:
            raise ValueError(
                f"max_response_bytes must be at least {MIN_RESPONSE_BUDGET_BYTES} for an answer"
                f" to fit, got {max_response_bytes}"
            )
        self._name = name
        self._version = version
        self._max_response_bytes = max_response_bytes
        self._tools: dict[str, ToolSpec] = {}
        self._prompts: dict[str, PromptSpec] = {}

    def register_tool(self, spec: ToolSpec) -> None:
        """Register one tool.

        ``ValueError`` is raised, and nothing is registered, for an empty name, a name
        already taken, an ``input_schema`` that is not an object schema, or ``annotations``
        that are not an object.
        """
        _require_name(spec.name, "tool")
        if spec.name in self._tools:
            raise ValueError(f"tool {spec.name!r} is already registered")
        if not isinstance(spec.input_schema, dict) or spec.input_schema.get("type") != "object":
            raise ValueError(f"the input schema of tool {spec.name!r} must be of type object")
        if spec.annotations is not None and not isinstance(spec.annotations, dict):
            raise ValueError(f"the annotations of tool {spec.name!r} must be an object")
        self._tools[spec.name] = spec

    def register_prompt(self, spec: PromptSpec) -> None:
        """Register one prompt.

        ``ValueError`` is raised, and nothing is registered, for an empty name, a name
        already taken, an argument without a name of its own, or an argument named twice.
        """
        _require_name(spec.name, "prompt")
        if spec.name in self._prompts:
            raise ValueError(f"prompt {spec.name!r} is already registered")
        named: set[str] = set()
        for argument in spec.arguments:
            name = argument.get("name") if isinstance(argument, dict) else None
            if not isinstance(name, str) or not name:
                raise ValueError(f"an argument of prompt {spec.name!r} has no name of its own")
            if name in named:
                raise ValueError(f"argument {name!r} of prompt {spec.name!r} is named twice")
            named.add(name)
        self._prompts[spec.name] = spec

    def list_tools(self) -> list[dict[str, Any]]:
        """The tools as ``tools/list`` returns them, by name. What comes back is a copy."""
        tools: list[dict[str, Any]] = []
        for name in sorted(self._tools):
            spec = self._tools[name]
            tool: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": copy.deepcopy(spec.input_schema),
            }
            if spec.annotations is not None:
                tool["annotations"] = copy.deepcopy(spec.annotations)
            tools.append(tool)
        return tools

    def list_prompts(self) -> list[dict[str, Any]]:
        """The prompts as ``prompts/list`` returns them, by name. What comes back is a copy."""
        prompts: list[dict[str, Any]] = []
        for name in sorted(self._prompts):
            spec = self._prompts[name]
            prompts.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "arguments": copy.deepcopy(list(spec.arguments)),
                }
            )
        return prompts

    def handle_message(self, ctx: McpContext, message: dict[str, Any]) -> dict[str, Any] | None:
        """Answer one message: ``None`` for a notification, a JSON-RPC 2.0 response otherwise.

        A notification is never answered, whatever its method. A message that is not a
        well-formed request is answered with the matching JSON-RPC error; so is a request for
        an unknown method. ``initialize`` and ``ping`` are answered for any context. The tools
        and prompts are served only to an authenticated caller: ``tools/list``, ``tools/call``,
        ``prompts/list`` and ``prompts/get`` are each refused when the context names no user,
        and a tool handler only ever receives a context whose ``actor`` is a ``UserRecord``.

        A tool's result is sent twice, as JSON text in ``content`` for the model to read and
        as ``structuredContent`` for a client to parse, both inside the context budget. A
        result that is not an object is sent as ``{"result": ...}``, since MCP requires
        ``structuredContent`` to be an object. A tool that fails, with a ``WsimError`` or with
        anything else, is answered with the same shape and ``isError`` set to ``True``.
        """
        try:
            method, params, req_id, is_notification = validate_jsonrpc_request(message)
        except JsonRpcProtocolError as fault:
            return jsonrpc_error(fault.req_id, fault.code, fault.message, fault.data)
        if is_notification:
            return None
        try:
            result = self._dispatch(ctx, method, params)
        except JsonRpcProtocolError as fault:
            return jsonrpc_error(req_id, fault.code, fault.message, fault.data)
        except Exception:
            logging.getLogger(__name__).error("method %r failed", method, exc_info=True)
            return jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, "Internal error")
        return jsonrpc_result(req_id, result)

    def _dispatch(self, ctx: McpContext, method: str, params: dict[str, Any]) -> Any:
        """The result of one request, or ``JsonRpcProtocolError`` when it cannot be served."""
        if method == "initialize":
            return {
                "protocolVersion": negotiate_protocol_version(params.get("protocolVersion")),
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": self._name, "version": self._version},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            self._require_user(ctx, method)
            return {"tools": self.list_tools()}
        if method == "tools/call":
            return self._call_tool(ctx, method, params)
        if method == "prompts/list":
            self._require_user(ctx, method)
            return {"prompts": self.list_prompts()}
        if method == "prompts/get":
            return self._get_prompt(ctx, method, params)
        raise JsonRpcProtocolError(JSONRPC_METHOD_NOT_FOUND, "Method not found")

    def _require_user(self, ctx: McpContext, method: str) -> None:
        """Refuse ``method`` for a context that names no user: nothing is served without one.

        A transport builds a context only once it has identified the caller, so a request
        never takes this path. The check stands between the tools and a transport that does
        not, and the error says which method arrived without a user.
        """
        if isinstance(ctx.actor, UserRecord):
            return
        raise JsonRpcProtocolError(
            JSONRPC_INTERNAL_ERROR,
            f"Internal error: {method} reached the server without an authenticated user",
            data=format_tool_error(UnauthenticatedError(f"{method} needs an authenticated user")),
        )

    def _budget(self, ctx: McpContext) -> int:
        """The budget of one call: the caller's own, where that is not above the server's."""
        return min(ctx.max_response_bytes, self._max_response_bytes)

    def _call_tool(self, ctx: McpContext, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Carry out one ``tools/call``, turning every failure into a result the caller can read."""
        self._require_user(ctx, method)
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _invalid_params("name must be a non-empty string")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise _invalid_params("arguments must be an object")
        spec = self._tools.get(name)
        if spec is None:
            # The code and the message are those the official MCP SDK answers with.
            raise JsonRpcProtocolError(JSONRPC_INVALID_PARAMS, f"unknown tool: {name!r}")
        try:
            outcome = spec.handler(ctx, arguments)
        except Exception as error:
            if not isinstance(error, WsimError):
                logging.getLogger(__name__).error("tool %r raised", name, exc_info=True)
            return self._failure(ctx, error)
        try:
            payload: Any = to_json_safe(outcome)
            if not isinstance(payload, dict):
                payload = {"result": payload}
            payload, _ = truncate_for_context(payload, max_bytes=self._budget(ctx))
        except Exception as error:
            logging.getLogger(__name__).warning(
                "tool %r returned a result that cannot be sent: %s", name, error
            )
            return self._failure(ctx, error)
        return _tool_result(payload, is_error=False)

    def _failure(self, ctx: McpContext, error: BaseException) -> dict[str, Any]:
        """The result for a tool that failed, whatever the failure was.

        The error is sent under the same budget as any result. Should even that fail, as when
        the error's own message cannot be encoded, a fixed payload takes its place.
        """
        try:
            payload, _ = truncate_for_context(format_tool_error(error), max_bytes=self._budget(ctx))
        except Exception:
            logging.getLogger(__name__).error(
                "the error of a tool could not be encoded", exc_info=True
            )
            payload = _unreportable()
        return _tool_result(payload, is_error=True)

    def _get_prompt(self, ctx: McpContext, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Render one prompt, or refuse the request when it names none that can be rendered."""
        self._require_user(ctx, method)
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _invalid_params("name must be a non-empty string")
        spec = self._prompts.get(name)
        if spec is None:
            raise JsonRpcProtocolError(JSONRPC_INVALID_PARAMS, f"unknown prompt: {name!r}")
        given = params.get("arguments", {})
        if not isinstance(given, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in given.items()
        ):
            raise _invalid_params("arguments must be an object of strings")
        arguments = {key: value for key, value in given.items()}
        missing = [
            argument["name"]
            for argument in spec.arguments
            if argument.get("required") and argument.get("name") not in arguments
        ]
        if missing:
            listed = ", ".join(repr(item) for item in missing)
            what = "argument" if len(missing) == 1 else "arguments"
            raise _invalid_params(f"missing required {what} {listed}")
        try:
            messages = spec.render(arguments)
        except WsimError as error:
            # The arguments of the request are all a prompt is given, so a platform error
            # raised here is about them; its envelope travels with the refusal.
            raise JsonRpcProtocolError(
                JSONRPC_INVALID_PARAMS,
                f"Invalid params: {error.message}",
                data=format_tool_error(error),
            ) from None
        except Exception:
            logging.getLogger(__name__).error("prompt %r raised", name, exc_info=True)
            raise JsonRpcProtocolError(JSONRPC_INTERNAL_ERROR, "Internal error") from None
        try:
            prompt: dict[str, Any] = to_json_safe(
                {"description": spec.description, "messages": messages}
            )
            # The cut form of an object is an object, with the report of the cut beside it.
            bounded: dict[str, Any] = truncate_for_context(prompt, max_bytes=self._budget(ctx))[0]
        except Exception:
            logging.getLogger(__name__).error("prompt %r cannot be sent", name, exc_info=True)
            raise JsonRpcProtocolError(JSONRPC_INTERNAL_ERROR, "Internal error") from None
        return bounded
