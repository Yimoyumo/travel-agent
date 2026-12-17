"""Graph invocation helper that optionally streams node progress events."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from travel_agent.domain.models import RuntimeState

EventEmitter = Callable[[str, dict[str, Any]], None]


def invoke_graph(
    graph: Any,
    graph_input: Any,
    config: Any,
    emit: EventEmitter | None = None,
) -> Any:
    """Invoke a graph synchronously or stream node events when a sink is given."""

    if emit is None or not hasattr(graph, "stream"):
        return graph.invoke(graph_input, config)
    for chunk in graph.stream(graph_input, config, stream_mode=["updates", "tasks"]):
        mode, data = _split_chunk(chunk)
        if mode == "tasks":
            _handle_task_event(data, emit)
        elif mode == "updates":
            _handle_update_event(data, emit)
    return None


def _split_chunk(chunk: Any) -> tuple[str, Any]:
    if isinstance(chunk, tuple) and len(chunk) == 2:
        mode, data = chunk
        return str(mode), data
    return "updates", chunk


def _handle_task_event(data: Any, emit: EventEmitter) -> None:
    if not isinstance(data, Mapping):
        return
    name = data.get("name")
    if not isinstance(name, str) or not name:
        return
    if "input" not in data:
        return
    if "result" in data or "error" in data or "interrupts" in data:
        return
    emit("node_started", {"node": name})


def _handle_update_event(data: Any, emit: EventEmitter) -> None:
    if not isinstance(data, Mapping):
        return
    for node, update in data.items():
        node_name = str(node)
        if node_name == "__interrupt__":
            continue
        runtime = _runtime_from_update(update)
        payload: dict[str, Any] = {"node": node_name}
        if runtime is not None:
            status = getattr(runtime, "status", None)
            payload.update(
                {
                    "status": str(getattr(status, "value", status)) if status is not None else None,
                    "progress": float(getattr(runtime, "progress", 0.0) or 0.0),
                    "detail": getattr(runtime, "detail", None),
                    "next_node": getattr(runtime, "next_node", None),
                    "last_step": getattr(runtime, "last_step", None),
                    "revision": getattr(runtime, "revision", None),
                }
            )
        emit("node_finished", payload)


def _runtime_from_update(update: Any) -> Any:
    if isinstance(update, Mapping):
        runtime = update.get("runtime")
    else:
        runtime = getattr(update, "runtime", None)
    if runtime is not None and not isinstance(runtime, (RuntimeState, Mapping)):
        return None
    return runtime


__all__ = ["EventEmitter", "invoke_graph"]
