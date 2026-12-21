"""MCP server connection configuration built from application settings.

All external travel data sources are accessed through existing MCP servers and
``langchain-mcp-adapters``. No provider HTTP API is implemented here.
"""

from __future__ import annotations

import os
import shlex
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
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

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})
_USER_TOOL_DIRS = ("~/.local/bin", "~/.cargo/bin")


def split_command_args(raw: str) -> list[str]:
    """Split a settings string containing command-line arguments."""

    raw = raw.strip()
    if not raw:
        return []
    return shlex.split(raw)


def _looks_like_url(value: str) -> bool:
    """Return whether ``value`` is a URL/package spec rather than a local path."""

    lowered = value.casefold()
    return "://" in value or lowered.startswith(
        ("git+", "github:", "http:", "https:", "ssh:", "file:")
    )


def _is_path_like_arg(raw: str) -> bool:
    """Return whether a stdio argument refers to a local filesystem path."""

    if not raw or raw.startswith("-"):
        return False
    if _looks_like_url(raw):
        return False
    if raw.startswith(("~", ".", "/", "\\")):
        return True
    if "/" in raw or "\\" in raw:
        return True
    return Path(raw).suffix.lower() in _SCRIPT_SUFFIXES


def _project_path(value: str, project_root: Path) -> Path:
    """Expand ``~`` and resolve relative paths from the project root."""

    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        path = project_root / path
    return path.resolve()


def resolve_executable(
    command: str,
    *,
    project_root: Path | None = None,
) -> str | None:
    """Resolve an executable from explicit paths, PATH or user-local bin dirs."""

    raw = command.strip()
    if not raw:
        return None
    root = PROJECT_ROOT if project_root is None else project_root
    expanded = os.path.expanduser(raw)
    has_separator = os.sep in expanded or (os.altsep is not None and os.altsep in expanded)
    candidate = Path(expanded)
    if has_separator or candidate.is_absolute():
        resolved = candidate if candidate.is_absolute() else root / candidate
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return str(resolved.resolve())
        return None

    search_paths = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    for directory in _USER_TOOL_DIRS:
        fallback = str(Path(os.path.expanduser(directory)))
        if fallback not in search_paths:
            search_paths.append(fallback)
    found = shutil.which(expanded, path=os.pathsep.join(search_paths))
    if found is None:
        return None
    return str(Path(found).resolve())


def _resolve_arg(raw: str, project_root: Path) -> str:
    """Resolve one stdio argument, preserving flags and non-path tokens."""

    if raw.startswith("-"):
        if "=" in raw:
            flag, value = raw.split("=", 1)
            if value and _is_path_like_arg(value):
                return f"{flag}={_project_path(value, project_root)}"
        return raw
    if not _is_path_like_arg(raw):
        return raw
    return str(_project_path(raw, project_root))


def resolve_stdio_args(
    args: Sequence[str],
    *,
    project_root: Path | None = None,
) -> list[str]:
    """Expand ``~`` and resolve file-like stdio args from the project root."""

    root = PROJECT_ROOT if project_root is None else project_root
    return [_resolve_arg(str(arg), root) for arg in args]


def resolve_stdio_connection(
    connection: Mapping[str, Any],
    *,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Return a stdio connection with command/script paths resolved."""

    resolved = dict(connection)
    if resolved.get("transport") != "stdio":
        return resolved
    root = PROJECT_ROOT if project_root is None else project_root
    raw_command = resolved.get("command")
    if isinstance(raw_command, str):
        executable = resolve_executable(raw_command, project_root=root)
        resolved["command"] = executable or raw_command.strip()
    raw_args = resolved.get("args")
    if isinstance(raw_args, (list, tuple)):
        resolved["args"] = resolve_stdio_args(
            [str(arg) for arg in raw_args],
            project_root=root,
        )
    return resolved


def resolve_connections(
    connections: Mapping[str, Connection],
    *,
    project_root: Path | None = None,
) -> dict[str, Connection]:
    """Return a copy of all MCP connections with local stdio paths resolved."""

    resolved: dict[str, Connection] = {}
    for name, connection in connections.items():
        item = resolve_stdio_connection(
            cast(Mapping[str, Any], connection),
            project_root=project_root,
        )
        resolved[str(name)] = cast(Connection, item)
    return resolved


def _local_script_path(raw: str, project_root: Path) -> Path | None:
    """Return the resolved path when an arg targets a local script file."""

    value = raw.split("=", 1)[1] if raw.startswith("-") and "=" in raw else raw
    if not value or value.startswith("-") or _looks_like_url(value):
        return None
    if not _is_path_like_arg(value):
        return None
    suffix = Path(value).suffix.lower()
    explicit = value.startswith(("~", "./", "../", "/"))
    if suffix not in _SCRIPT_SUFFIXES and not explicit:
        return None
    return _project_path(value, project_root)


def stdio_connection_issue(
    connection: Mapping[str, Any],
    *,
    label: str = "MCP",
    project_root: Path | None = None,
) -> str | None:
    """Return a clear reason when a stdio server cannot start locally."""

    if connection.get("transport") != "stdio":
        return None
    root = PROJECT_ROOT if project_root is None else project_root
    raw_command = str(connection.get("command") or "").strip()
    if not raw_command:
        return f"{label} MCP 命令不可用: <empty>"
    if resolve_executable(raw_command, project_root=root) is None:
        return f"{label} MCP 命令不可用: {raw_command}"
    raw_args = connection.get("args")
    args: Sequence[Any] = raw_args if isinstance(raw_args, (list, tuple)) else ()
    for item in args:
        script = _local_script_path(str(item), root)
        if script is not None and not script.is_file():
            return f"{label} MCP 脚本不存在: {script}（请运行 make install-mcp）"
    return None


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

    raw = connections if connections is not None else build_connections(settings)
    resolved = resolve_connections(raw)
    return MultiServerMCPClient(resolved, handle_tool_errors=False)


__all__ = [
    "PROJECT_ROOT",
    "PROVIDER_BY_SERVER",
    "SERVER_AMAP",
    "SERVER_FLIGGY",
    "SERVER_NAMES",
    "SERVER_TAVILY",
    "SERVER_TRAIN",
    "SERVER_TRIP",
    "build_connections",
    "create_mcp_client",
    "resolve_connections",
    "resolve_executable",
    "resolve_stdio_args",
    "resolve_stdio_connection",
    "split_command_args",
    "stdio_connection_issue",
]
