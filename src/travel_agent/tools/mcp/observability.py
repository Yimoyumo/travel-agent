"""Thread-safe in-memory observability for MCP discovery and tool calls.

The recorder is intentionally independent of MCP transports and networking so it
can be shared by adapters, session managers and diagnostics endpoints. Every
read returns a freshly built JSON-serializable dictionary; callers may mutate
the result without affecting internal state.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from travel_agent.core.time import utc_now


def _require_name(value: str, label: str) -> str:
    """Return a stripped identifier or raise when it is blank."""
    normalized = value.strip() if isinstance(value, str) else ""
    if not normalized:
        raise ValueError(f"{label} must be a non-empty string")
    return normalized


def _normalize_latency(value: float) -> float:
    """Clamp latency to a finite non-negative float in milliseconds."""
    try:
        latency = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(latency) or latency < 0.0:
        return 0.0
    return latency


def _normalize_count(value: int) -> int:
    """Clamp an integer count to a non-negative value."""
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, count)


def _normalize_error(value: str | None) -> str | None:
    """Return a stripped error message, or ``None`` when blank or absent."""
    if not isinstance(value, str):
        return None
    message = value.strip()
    return message or None


def _iso(value: datetime | None) -> str | None:
    """Serialize an optional timestamp as ISO-8601 text."""
    return None if value is None else value.isoformat()


def _average(total: float, count: int) -> float | None:
    """Return the average latency, or ``None`` when no samples exist."""
    return None if count <= 0 else total / count


@dataclass(slots=True)
class _ToolMetrics:
    """Per-tool call counters and latency totals for one MCP server."""

    call_count: int = 0
    call_failures: int = 0
    last_call_at: datetime | None = None
    last_call_success_at: datetime | None = None
    last_error: str | None = None
    last_latency_ms: float | None = None
    total_latency_ms: float = 0.0

    def record(
        self,
        *,
        success: bool,
        latency_ms: float,
        error: str | None,
        at: datetime,
    ) -> None:
        """Apply one tool call outcome to this tool's counters."""
        self.call_count += 1
        if not success:
            self.call_failures += 1
        else:
            self.last_call_success_at = at
        self.last_call_at = at
        self.last_latency_ms = latency_ms
        self.total_latency_ms += latency_ms
        if error is not None:
            self.last_error = error

    def snapshot(self, tool_name: str) -> dict[str, Any]:
        """Return a JSON-serializable copy of this tool's metrics."""
        return {
            "tool_name": tool_name,
            "call_count": self.call_count,
            "call_failures": self.call_failures,
            "last_call_at": _iso(self.last_call_at),
            "last_call_success_at": _iso(self.last_call_success_at),
            "last_error": self.last_error,
            "call_latency_ms": self.last_latency_ms,
            "call_latency_total_ms": self.total_latency_ms,
            "call_latency_avg_ms": _average(self.total_latency_ms, self.call_count),
        }


@dataclass(slots=True)
class _ServerMetrics:
    """Per-server discovery and call counters with per-tool breakdown."""

    server_name: str
    discovery_count: int = 0
    discovery_failures: int = 0
    tool_count: int = 0
    last_checked_at: datetime | None = None
    last_discovery_success_at: datetime | None = None
    last_error: str | None = None
    last_discovery_latency_ms: float | None = None
    total_discovery_latency_ms: float = 0.0
    call_count: int = 0
    call_failures: int = 0
    last_call_at: datetime | None = None
    last_call_success_at: datetime | None = None
    last_call_error: str | None = None
    last_call_latency_ms: float | None = None
    total_call_latency_ms: float = 0.0
    tools: dict[str, _ToolMetrics] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable copy of this server's metrics."""
        return {
            "server_name": self.server_name,
            "discovery_count": self.discovery_count,
            "discovery_failures": self.discovery_failures,
            "tool_count": self.tool_count,
            "last_checked_at": _iso(self.last_checked_at),
            "last_discovery_success_at": _iso(self.last_discovery_success_at),
            "last_error": self.last_error,
            "discovery_latency_ms": self.last_discovery_latency_ms,
            "discovery_latency_total_ms": self.total_discovery_latency_ms,
            "discovery_latency_avg_ms": _average(
                self.total_discovery_latency_ms,
                self.discovery_count,
            ),
            "call_count": self.call_count,
            "call_failures": self.call_failures,
            "last_call_at": _iso(self.last_call_at),
            "last_call_success_at": _iso(self.last_call_success_at),
            "last_call_error": self.last_call_error,
            "call_latency_ms": self.last_call_latency_ms,
            "call_latency_total_ms": self.total_call_latency_ms,
            "call_latency_avg_ms": _average(self.total_call_latency_ms, self.call_count),
            "tools": {
                tool_name: self.tools[tool_name].snapshot(tool_name)
                for tool_name in sorted(self.tools)
            },
        }


class MCPObservability:
    """Thread-safe recorder for MCP discovery and tool call diagnostics.

    Callers pass already measured latency in milliseconds. Negative, non-finite
    or non-numeric latencies are normalized to ``0.0``. Server and tool names
    are stripped; blank names raise ``ValueError``. Unknown servers and tools
    are created on first recorded outcome. ``last_error`` and ``last_call_error``
    retain the most recent non-empty error message and are not cleared by later
    successful calls. ``server_status`` for an unseen server returns a zeroed
    snapshot without inserting it.
    """

    def __init__(self, *, now: Callable[[], datetime] = utc_now) -> None:
        """Create an empty recorder using an injectable UTC timestamp source."""
        self._now = now
        self._lock = threading.Lock()
        self._servers: dict[str, _ServerMetrics] = {}

    def record_discovery(
        self,
        server_name: str,
        *,
        success: bool,
        latency_ms: float,
        tool_count: int = 0,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Record one discovery attempt and return the updated server snapshot."""
        name = _require_name(server_name, "server_name")
        latency = _normalize_latency(latency_ms)
        count = _normalize_count(tool_count)
        message = _normalize_error(error)
        timestamp = self._now()
        with self._lock:
            server = self._servers.setdefault(name, _ServerMetrics(server_name=name))
            server.discovery_count += 1
            if success:
                server.last_discovery_success_at = timestamp
            else:
                server.discovery_failures += 1
            server.tool_count = count
            server.last_checked_at = timestamp
            server.last_discovery_latency_ms = latency
            server.total_discovery_latency_ms += latency
            if message is not None:
                server.last_error = message
            return server.snapshot()

    def record_call(
        self,
        server_name: str,
        tool_name: str,
        *,
        success: bool,
        latency_ms: float,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Record one tool invocation and return the updated server snapshot."""
        name = _require_name(server_name, "server_name")
        tool = _require_name(tool_name, "tool_name")
        latency = _normalize_latency(latency_ms)
        message = _normalize_error(error)
        timestamp = self._now()
        with self._lock:
            server = self._servers.setdefault(name, _ServerMetrics(server_name=name))
            tool_metrics = server.tools.setdefault(tool, _ToolMetrics())
            server.call_count += 1
            if success:
                server.last_call_success_at = timestamp
            else:
                server.call_failures += 1
            server.last_call_at = timestamp
            server.last_call_latency_ms = latency
            server.total_call_latency_ms += latency
            if message is not None:
                server.last_call_error = message
            tool_metrics.record(
                success=success,
                latency_ms=latency,
                error=message,
                at=timestamp,
            )
            return server.snapshot()

    def server_status(self, server_name: str) -> dict[str, Any]:
        """Return a JSON-serializable snapshot for one server."""
        name = _require_name(server_name, "server_name")
        with self._lock:
            server = self._servers.get(name)
            if server is None:
                return _ServerMetrics(server_name=name).snapshot()
            return server.snapshot()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a JSON-serializable snapshot of all servers keyed by name."""
        with self._lock:
            return {
                server_name: self._servers[server_name].snapshot()
                for server_name in sorted(self._servers)
            }

    def reset(self) -> None:
        """Remove all recorded server, tool and latency state."""
        with self._lock:
            self._servers.clear()
