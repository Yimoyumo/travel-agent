"""Shared runtime helpers for parent graph nodes."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine, Sequence
from contextvars import copy_context
from typing import Any, TypeVar

from langchain_core.runnables import RunnableConfig

from travel_agent.agents.protocols import PlannerLike, ResearchLike, ValidatorLike
from travel_agent.config import Settings
from travel_agent.domain.enums import ErrorLayer, WorkflowStatus
from travel_agent.domain.models import NodeTrace, RuntimeState, utc_now
from travel_agent.domain.state import ParentState
from travel_agent.services.metrics import drain_active_metrics, merge_metrics
from travel_agent.tools.gateway import ToolGateway

T = TypeVar("T")


def run_coroutine_sync(coro: Coroutine[Any, Any, T]) -> T:
    """Run an async gateway/agent call from a synchronous LangGraph node."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    result_box: list[T] = []
    error_box: list[BaseException] = []

    def _runner() -> None:
        try:
            result_box.append(asyncio.run(coro))
        except BaseException as exc:  # pragma: no cover - propagated below
            error_box.append(exc)

    thread = threading.Thread(target=copy_context().run, args=(_runner,), daemon=True)
    thread.start()
    thread.join()
    if error_box:
        raise error_box[0]
    if not result_box:
        raise RuntimeError("async worker returned no result")
    return result_box[0]


def make_thread_config(thread_id: str) -> RunnableConfig:
    """Build a LangGraph config for one checkpoint thread."""

    return {"configurable": {"thread_id": thread_id}}


class GraphNodeContext:
    """Shared dependencies and runtime-state helper for graph node mixins."""

    planner: PlannerLike
    research: ResearchLike
    validator: ValidatorLike
    gateway: ToolGateway
    settings: Settings
    output_dir: str | None
    write_tool_name: str

    def _runtime(
        self,
        state: ParentState,
        *,
        node: str,
        status: WorkflowStatus,
        next_node: str | None,
        progress: float,
        event: str = "completed",
        detail: str | None = None,
        repair_count: int | None = None,
        approval_rounds: int | None = None,
        revision: int | None = None,
        error_layers: Sequence[ErrorLayer] = (),
    ) -> RuntimeState:
        """Build an updated runtime snapshot with an appended node trace entry."""

        current = state.get("runtime") or RuntimeState()
        trace = NodeTrace(
            node=node,
            event=event,
            timestamp=utc_now(),
            detail=detail,
            error_layers=list(dict.fromkeys(error_layers)),
        )
        updates: dict[str, Any] = {
            "status": status,
            "next_node": next_node,
            "last_step": node,
            "progress": progress,
            "updated_at": utc_now(),
            "node_trace": [*current.node_trace, trace],
            "metrics": merge_metrics(current.metrics, drain_active_metrics()),
        }
        if repair_count is not None:
            updates["repair_count"] = repair_count
        if approval_rounds is not None:
            updates["approval_rounds"] = approval_rounds
        if revision is not None:
            updates["revision"] = revision
        return current.model_copy(update=updates)


__all__ = [
    "GraphNodeContext",
    "make_thread_config",
    "run_coroutine_sync",
]
