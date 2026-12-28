"""The Model Context Protocol server of the platform, and what a transport imports from it.

A transport parses what arrives with :func:`parse_jsonrpc_message`, builds an
:class:`McpContext` for the authenticated caller, and hands both to :class:`McpServer`.
Tool and prompt modules register :class:`ToolSpec` and :class:`PromptSpec` objects with the
server. The rules of the protocol, the error envelope and the context budget live in
:mod:`wsim.mcp.protocol`; the server itself in :mod:`wsim.mcp.registry`.
"""

from wsim.mcp.protocol import (
    DEFAULT_MAX_RESPONSE_BYTES,
    INTERNAL_ERROR_CODE,
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    JSONRPC_VERSION,
    MIN_RESPONSE_BUDGET_BYTES,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    JsonRpcProtocolError,
    ToolOutputError,
    error_hint,
    format_tool_error,
    jsonrpc_error,
    jsonrpc_result,
    negotiate_protocol_version,
    parse_jsonrpc_message,
    strict_json_text,
    to_json_safe,
    truncate_for_context,
    validate_jsonrpc_request,
)
from wsim.mcp.registry import McpContext, McpServer, PromptSpec, ToolSpec

__all__ = [
    "DEFAULT_MAX_RESPONSE_BYTES",
    "INTERNAL_ERROR_CODE",
    "JSONRPC_INTERNAL_ERROR",
    "JSONRPC_INVALID_PARAMS",
    "JSONRPC_INVALID_REQUEST",
    "JSONRPC_METHOD_NOT_FOUND",
    "JSONRPC_PARSE_ERROR",
    "JSONRPC_VERSION",
    "MIN_RESPONSE_BUDGET_BYTES",
    "PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "JsonRpcProtocolError",
    "McpContext",
    "McpServer",
    "PromptSpec",
    "ToolOutputError",
    "ToolSpec",
    "error_hint",
    "format_tool_error",
    "jsonrpc_error",
    "jsonrpc_result",
    "negotiate_protocol_version",
    "parse_jsonrpc_message",
    "strict_json_text",
    "to_json_safe",
    "truncate_for_context",
    "validate_jsonrpc_request",
]
