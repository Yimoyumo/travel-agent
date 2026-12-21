"""Shared models, protocols and descriptors for persistent MCP sessions."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

from travel_agent.tools.mcp.discovery import (
    _extract_schema_from_tool,
    _jsonable_schema,
)

if TYPE_CHECKING:
    from travel_agent.tools.mcp.session_manager import MCPSessionManager


class MCPSessionProtocol(Protocol):
    """Minimal MCP session surface used by the persistent session manager."""

    async def list_tools(self) -> Any:
        """List tools exposed by this MCP session."""
        ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        """Invoke one MCP tool on this session and return the raw result."""
        ...


class MCPSessionClientProtocol(Protocol):
    """Client exposing one async context manager per MCP server session."""

    def session(self, server_name: str) -> AbstractAsyncContextManager[Any]:
        """Return the session async context manager for ``server_name``."""
        ...


class MCPSessionManagerProtocol(Protocol):
    """Minimal persistent session manager surface used by the adapter."""

    async def list_tools(self, server_name: str) -> Sequence[Any]:
        """Return persistent tool wrappers discovered on ``server_name``."""
        ...

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> Any:
        """Invoke an MCP tool on the persistent session and return its raw result."""
        ...

    def shutdown(self, timeout: float | None = None) -> None:
        """Synchronously close sessions and stop the manager loop."""
        ...


class MCPSessionUnavailableError(ConnectionError):
    """Raised while an MCP server is cooling down after a session failure.

    Subclasses :class:`ConnectionError` so ``classify_mcp_error`` maps it to
    the retryable ``mcp_connection_error`` execution layer.
    """

    def __init__(
        self,
        server_name: str,
        *,
        retry_after_seconds: float,
        last_error: BaseException | None = None,
    ) -> None:
        self.server_name = server_name
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        self.last_error = last_error
        cause = f": {last_error}" if last_error is not None else ""
        super().__init__(
            f"MCP server {server_name!r} is cooling down after a session failure "
            f"(retry in {self.retry_after_seconds:.3f}s){cause}"
        )


@dataclass(slots=True)
class _ServerState:
    """Loop-local state for one MCP server (touched only on the manager loop)."""

    server_name: str
    lock: asyncio.Lock
    semaphore: asyncio.Semaphore
    owner_task: asyncio.Task[None] | None = None
    ready: asyncio.Event | None = None
    stop_event: asyncio.Event | None = None
    session: Any = None
    error: Exception | None = None
    cooldown_until: float | None = None
    last_error: BaseException | None = None


def _tool_field(raw: Any, name: str, default: Any = None) -> Any:
    """Read a tool attribute from either a mapping or an MCP tool object."""
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def _tool_schema(raw: Any) -> dict[str, Any]:
    """Return a JSON-compatible input schema for a raw MCP tool descriptor."""
    if isinstance(raw, Mapping):
        for key in ("inputSchema", "input_schema", "parameters", "args"):
            value = raw.get(key)
            if isinstance(value, Mapping):
                return cast(dict[str, Any], _jsonable_schema(dict(value)))
        return {"type": "object", "properties": {}}
    return _extract_schema_from_tool(raw)


@dataclass(frozen=True, slots=True)
class PersistentMCPTool:
    """MCP tool wrapper bound to a persistent session managed by the manager."""

    manager: MCPSessionManager
    server_name: str
    name: str
    description: str
    input_schema: dict[str, Any]

    @property
    def inputSchema(self) -> dict[str, Any]:
        """Camel-case alias matching native MCP tool descriptors."""
        return self.input_schema

    async def ainvoke(
        self,
        arguments: Mapping[str, Any],
        config: Any = None,
    ) -> Any:
        """Invoke the tool on its persistent session and return the raw result."""
        del config
        return await self.manager.call_tool(self.server_name, self.name, arguments)


__all__ = [
    "MCPSessionClientProtocol",
    "MCPSessionManagerProtocol",
    "MCPSessionProtocol",
    "MCPSessionUnavailableError",
    "PersistentMCPTool",
]
