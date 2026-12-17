"""Context-local tool event bridge between gateway calls and run coordinators."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from typing import Any

ToolEventSink = Callable[[dict[str, Any]], None]

_tool_event_sink: ContextVar[ToolEventSink | None] = ContextVar(
    "travel_agent_tool_event_sink",
    default=None,
)


def bind_tool_event_sink(sink: ToolEventSink) -> Token[ToolEventSink | None]:
    """Bind a tool event sink for the current execution context."""

    return _tool_event_sink.set(sink)


def reset_tool_event_sink(token: Token[ToolEventSink | None]) -> None:
    """Restore the previous tool event sink for the current context."""

    _tool_event_sink.reset(token)


def emit_tool_event(payload: dict[str, Any]) -> None:
    """Emit a tool call event when a run coordinator sink is bound."""

    sink = _tool_event_sink.get()
    if sink is None:
        return
    sink(payload)


__all__ = [
    "ToolEventSink",
    "bind_tool_event_sink",
    "emit_tool_event",
    "reset_tool_event_sink",
]
