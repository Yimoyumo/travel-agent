"""MCP server connection configuration built from application settings.

All external travel data sources are accessed through existing MCP servers and
``langchain-mcp-adapters``. No provider HTTP API is implemented here.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import Connection

from travel_agent.config import Settings
from travel_agent.config import settings as default_settings

SERVER_TRAIN = "train"
SERVER_AMAP = "amap"
SERVER_TAVILY = "tavily"
SERVER_FLIGGY = "fliggy"
SERVER_TRIP = "trip"

SERVER_NAMES: tuple[str, ...] = (
    SERVER_TRAIN,
    SERVER_AMAP,
    SERVER_TAVILY,
    SERVER_FLIGGY,
    SERVER_TRIP,
)

PROVIDER_BY_SERVER: dict[str, str] = {
    SERVER_TRAIN: "12306",
    SERVER_AMAP: "amap",
    SERVER_TAVILY: "tavily",
    SERVER_FLIGGY: "fliggy",
    SERVER_TRIP: "trip.com",
}


def split_command_args(raw: str) -> list[str]:
    """Split a settings string containing command-line arguments."""

    raw = raw.strip()
    if not raw:
        return []
    return shlex.split(raw)


def _with_api_key(url: str, key: str, *, param_name: str = "key") -> str:
    """Return ``url`` with ``param_name`` set to ``key`` when a key is provided."""

    if not key:
        return url
    parts = urlsplit(url)
    query = [(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)]
    query = [(name, value) for name, value in query if name != param_name]
    query.append((param_name, key))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _streamable_http_connection(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> Connection:
    connection: dict[str, Any] = {"transport": "streamable_http", "url": url}
    if headers:
        connection["headers"] = dict(headers)
    return cast(Connection, connection)


def _stdio_connection(
    *,
    command: str,
    args: str,
    env: Mapping[str, str] | None = None,
) -> Connection:
    command = command.strip()
    if not command:
        raise ValueError("MCP stdio command must not be empty")
    connection: dict[str, Any] = {
        "transport": "stdio",
        "command": command,
        "args": split_command_args(args),
    }
    if env:
        connection["env"] = dict(env)
    return cast(Connection, connection)


def build_connections(settings: Settings | None = None) -> dict[str, Connection]:
    """Build ``MultiServerMCPClient`` connections from :class:`Settings`.

    Secrets are read at runtime from settings/environment and are never
    hard-coded. High德 (Amap) accepts the key in the URL query string, Tavily
    uses a Bearer header, and the stdio servers receive configuration through
    command arguments or environment variables.
    """

    cfg = settings if settings is not None else default_settings

    train_url = cfg.train_mcp_url.strip()
    if not train_url:
        raise ValueError("TRAIN_MCP_URL must not be empty")
    train = _streamable_http_connection(train_url)

    amap_url = _with_api_key(
        cfg.amap_mcp_url.strip(),
        cfg.amap_api_key.strip(),
        param_name="key",
    )
    if not amap_url:
        raise ValueError("AMAP_MCP_URL must not be empty")
    amap = _streamable_http_connection(amap_url)

    tavily_url = cfg.tavily_mcp_url.strip()
    if not tavily_url:
        raise ValueError("TAVILY_MCP_URL must not be empty")
    tavily_key = cfg.tavily_api_key.strip()
    tavily_headers = {"Authorization": f"Bearer {tavily_key}"} if tavily_key else None
    tavily = _streamable_http_connection(tavily_url, headers=tavily_headers)

    fliggy_env: dict[str, str] = {}
    fliggy_key = cfg.flyai_api_key.strip() or cfg.fliggy_api_key.strip()
    if fliggy_key:
        fliggy_env["FLYAI_API_KEY"] = fliggy_key
    fliggy = _stdio_connection(
        command=cfg.fliggy_mcp_command,
        args=cfg.fliggy_mcp_args,
        env=fliggy_env or None,
    )

    trip = _stdio_connection(
        command=cfg.trip_mcp_command,
        args=cfg.trip_mcp_args,
    )

    return {
        SERVER_TRAIN: train,
        SERVER_AMAP: amap,
        SERVER_TAVILY: tavily,
        SERVER_FLIGGY: fliggy,
        SERVER_TRIP: trip,
    }


def create_mcp_client(
    settings: Settings | None = None,
    *,
    connections: Mapping[str, Connection] | None = None,
) -> MultiServerMCPClient:
    """Create a ``MultiServerMCPClient`` configured from settings.

    Tool execution errors are raised instead of being converted to friendly
    error messages so the adapter can classify them into project error layers.
    """

    resolved = dict(connections) if connections is not None else build_connections(settings)
    return MultiServerMCPClient(resolved, handle_tool_errors=False)


__all__ = [
    "PROVIDER_BY_SERVER",
    "SERVER_AMAP",
    "SERVER_FLIGGY",
    "SERVER_NAMES",
    "SERVER_TAVILY",
    "SERVER_TRAIN",
    "SERVER_TRIP",
    "build_connections",
    "create_mcp_client",
    "split_command_args",
]
