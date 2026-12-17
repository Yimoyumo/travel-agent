"""Classification of MCP, transport and tool failures into project error layers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from jsonschema.exceptions import ValidationError
from langchain_core.tools import ToolException
from mcp.shared.exceptions import McpError

from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools.base import ToolError, ToolFailure


def _error_message_from_content(exc: ToolException) -> str:
    """Return a non-empty message for a LangChain tool exception."""
    message = str(exc)
    return message or type(exc).__name__


def classify_mcp_error(
    exc: BaseException,
    *,
    capability: Capability | None = None,
    server_name: str | None = None,
    tool_name: str | None = None,
) -> ToolError:
    """Classify MCP/transport/tool failures into unified project error layers."""

    if isinstance(exc, ToolFailure):
        return exc.error

    detail: dict[str, Any] = {}
    if capability is not None:
        detail["capability"] = capability.value
    if server_name is not None:
        detail["server"] = server_name
    if tool_name is not None:
        detail["tool"] = tool_name

    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="timeout",
            message="MCP 工具调用超时",
            retryable=True,
            details=detail,
        )

    if isinstance(exc, McpError):
        error = getattr(exc, "error", None)
        code = getattr(error, "code", None)
        message = str(getattr(error, "message", None) or exc)
        mcp_code = code if isinstance(code, int) else -32000
        details = {**detail, "mcp_code": mcp_code}
        if mcp_code == -32602:
            return ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_invalid_params",
                message=f"MCP 参数错误: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code == -32600:
            return ToolError(
                layer=ErrorLayer.PARSING,
                code="mcp_invalid_request",
                message=f"MCP 请求格式错误: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code == -32601:
            return ToolError(
                layer=ErrorLayer.ROUTING,
                code="mcp_method_not_found",
                message=f"MCP 方法不存在: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code in {-32001, -32000}:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_connection_error",
                message=f"MCP 连接错误: {message}",
                retryable=True,
                details=details,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_internal_error",
            message=f"MCP 执行错误: {message}",
            retryable=mcp_code == -32603,
            details=details,
        )

    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        details = {**detail, "status_code": status_code}
        if 300 <= status_code < 400:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_http_redirect",
                message=f"MCP 服务返回重定向 {status_code}，不自动跟随重试",
                retryable=False,
                details=details,
            )
        if status_code in {408, 429} or status_code >= 500:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_http_server_error",
                message=f"MCP 服务暂时不可用: HTTP {status_code}",
                retryable=True,
                details=details,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_http_client_error",
            message=f"MCP 请求失败: HTTP {status_code}",
            retryable=False,
            details=details,
        )

    if isinstance(exc, httpx.RequestError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_connection_error",
            message=f"MCP 连接失败: {exc}",
            retryable=True,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, ConnectionError | OSError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_connection_error",
            message=f"MCP 连接错误: {exc}",
            retryable=True,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, ToolException):
        message = _error_message_from_content(exc)
        lowered = message.casefold()
        parameter_tokens = ("invalid", "validation", "参数", "required", "schema")
        if any(token in lowered for token in parameter_tokens):
            return ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_invalid_params",
                message=f"MCP 工具参数错误: {message}",
                retryable=False,
                details=detail,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_tool_error",
            message=f"MCP 工具执行失败: {message}",
            retryable=False,
            details=detail,
        )

    if isinstance(exc, ValidationError):
        return ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_parameter_validation_failed",
            message=f"MCP 参数校验失败: {exc.message}",
            retryable=False,
            details={**detail, "path": list(exc.absolute_path)},
        )

    if isinstance(exc, json.JSONDecodeError):
        return ToolError(
            layer=ErrorLayer.RESULT,
            code="mcp_invalid_result",
            message=f"MCP 返回结果无法解析: {exc}",
            retryable=False,
            details=detail,
        )

    if isinstance(exc, ValueError | TypeError):
        return ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_invalid_params",
            message=f"MCP 参数错误: {exc}",
            retryable=False,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, KeyError | AttributeError):
        return ToolError(
            layer=ErrorLayer.RESULT,
            code="mcp_result_error",
            message=f"MCP 结果结构异常: {exc}",
            retryable=False,
            details={**detail, "exception_type": type(exc).__name__},
        )

    return ToolError(
        layer=ErrorLayer.EXECUTION,
        code="mcp_execution_error",
        message=str(exc) or type(exc).__name__,
        retryable=True,
        details={**detail, "exception_type": type(exc).__name__},
    )
