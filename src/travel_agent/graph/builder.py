"""LangGraph parent graph: clarify → research → plan → validate → approval → save."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph._node import StateNode
from langgraph.graph.state import CompiledStateGraph

from travel_agent.agents.planner import PlannerAgent
from travel_agent.agents.protocols import PlannerLike, ResearchLike, ValidatorLike
from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.domain.state import ParentState
from travel_agent.graph.nodes import (
    ApprovalNodes,
    ClarifyNodes,
    EnrichNodes,
    PlanNodes,
    RepairNodes,
    ResearchNodes,
    SaveNodes,
    ValidateNodes,
)
from travel_agent.graph.nodes.approval import _coerce_decision as _coerce_decision
from travel_agent.graph.nodes.approval import _parse_approval_response as _parse_approval_response
from travel_agent.graph.runtime import make_thread_config as make_thread_config
from travel_agent.graph.runtime import run_coroutine_sync as run_coroutine_sync
from travel_agent.services.checkpoint import open_sqlite_checkpointer
from travel_agent.services.metrics import (
    MetricsRecorder,
    bind_metrics_scope,
    reset_metrics_scope,
)
from travel_agent.tools.gateway import ToolGateway


class TravelGraphBuilder(
    ClarifyNodes,
    ResearchNodes,
    PlanNodes,
    EnrichNodes,
    ValidateNodes,
    RepairNodes,
    ApprovalNodes,
    SaveNodes,
):
    """Assemble the multi-agent parent graph with SQLite checkpointing."""

    def __init__(
        self,
        *,
        gateway: ToolGateway,
        planner: PlannerLike | None = None,
        research: ResearchLike | None = None,
        validator: ValidatorLike | None = None,
        write_tool_name: str = "save-itinerary",
        settings: Settings | None = None,
        output_dir: str | None = None,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        checkpoint_path: str | Path | None = None,
    ) -> None:
        self.gateway = gateway
        self.planner: PlannerLike = planner if planner is not None else PlannerAgent()
        self.research: ResearchLike = research if research is not None else ResearchAgent(gateway)
        self.validator: ValidatorLike = validator if validator is not None else ValidatorAgent()
        self.write_tool_name = write_tool_name
        self.settings = settings if settings is not None else default_settings
        self.output_dir = output_dir
        self._owned_connection: sqlite3.Connection | None = None
        if checkpointer is not None:
            self.checkpointer: BaseCheckpointSaver[Any] = checkpointer
        else:
            path = (
                checkpoint_path if checkpoint_path is not None else self.settings.checkpoint_db_path
            )
            saver, connection = open_sqlite_checkpointer(path)
            self.checkpointer = saver
            self._owned_connection = connection
        self._compiled: CompiledStateGraph[ParentState, None, ParentState, ParentState] | None = (
            None
        )

    def compile(self) -> CompiledStateGraph[ParentState, None, ParentState, ParentState]:
        """Compile (and cache) the parent graph."""

        if self._compiled is not None:
            return self._compiled
        graph: StateGraph[ParentState] = StateGraph(ParentState)
        graph.add_node("clarify", self._node_with_metrics(self._clarify_node))
        graph.add_node("ask_clarification", self._node_with_metrics(self._ask_clarification_node))
        graph.add_node("research", self._node_with_metrics(self._research_node))
        graph.add_node("plan", self._node_with_metrics(self._plan_node))
        graph.add_node("enrich", self._node_with_metrics(self._enrich_node))
        graph.add_node("validate", self._node_with_metrics(self._validate_node))
        graph.add_node("repair", self._node_with_metrics(self._repair_node))
        graph.add_node("request_approval", self._node_with_metrics(self._request_approval_node))
        graph.add_node("approval", self._node_with_metrics(self._approval_node))
        graph.add_node("save", self._node_with_metrics(self._save_node))

        graph.add_edge(START, "clarify")
        graph.add_conditional_edges(
            "clarify",
            self._after_clarify,
            {
                "research": "research",
                "ask_clarification": "ask_clarification",
                END: END,
            },
        )
        graph.add_edge("ask_clarification", "clarify")
        graph.add_edge("research", "plan")
        graph.add_conditional_edges(
            "plan",
            self._after_plan,
            {"enrich": "enrich", END: END},
        )
        graph.add_conditional_edges(
            "enrich",
            self._after_enrich,
            {"validate": "validate", END: END},
        )
        graph.add_conditional_edges(
            "validate",
            self._after_validate,
            {"request_approval": "request_approval", "repair": "repair", END: END},
        )
        graph.add_conditional_edges(
            "repair",
            self._after_repair,
            {"research": "research", "plan": "plan"},
        )
        graph.add_edge("request_approval", "approval")
        graph.add_conditional_edges(
            "approval",
            self._after_approval,
            {"save": "save", "repair": "repair", END: END},
        )
        graph.add_edge("save", END)
        self._compiled = graph.compile(checkpointer=self.checkpointer)
        return self._compiled

    def _node_with_metrics(
        self,
        node: Callable[[ParentState], ParentState],
    ) -> StateNode[ParentState, None]:
        """Wrap one node in a fresh metrics scope drained by ``_runtime``."""

        def wrapped(state: ParentState) -> ParentState:
            token = bind_metrics_scope(MetricsRecorder())
            try:
                return node(state)
            finally:
                reset_metrics_scope(token)

        return wrapped

    # Convenience alias used by callers that use build().
    def build(self) -> CompiledStateGraph[ParentState, None, ParentState, ParentState]:
        """Compile and return the travel-planning graph."""
        return self.compile()

    def close(self) -> None:
        """Close the owned SQLite checkpoint connection, if any."""

        if self._owned_connection is not None:
            self._owned_connection.close()
            self._owned_connection = None

    def __enter__(self) -> TravelGraphBuilder:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: Any,
    ) -> None:
        del exc_type, exc, traceback
        self.close()


__all__ = [
    "TravelGraphBuilder",
    "make_thread_config",
    "run_coroutine_sync",
]
