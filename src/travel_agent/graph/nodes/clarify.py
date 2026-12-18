"""Clarification graph nodes and routing."""

from __future__ import annotations

from typing import Any

from langgraph.graph import END
from langgraph.types import interrupt

from travel_agent.domain.enums import AgentStatus, WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


def _with_stored_answers(planner: Any, request: Any) -> Any:
    """Re-apply recorded clarification answers so constraints stay in sync."""

    answers = getattr(request, "clarification_answers", None)
    if not answers:
        return request
    return planner.apply_clarification_answers(
        request,
        [answer.model_dump(mode="json") for answer in answers],
    )


class ClarifyNodes(GraphNodeContext):
    """Clarification node implementations mixed into the graph builder."""

    def _clarify_node(self, state: ParentState) -> ParentState:
        request = _with_stored_answers(self.planner, state["request"])
        enriched = self.planner.enrich_request(request)
        result = self.planner.clarify(enriched)
        if result.status is AgentStatus.NEEDS_INPUT:
            runtime = self._runtime(
                state,
                node="clarify",
                status=WorkflowStatus.CLARIFYING,
                next_node="ask_clarification",
                progress=0.05,
                event="needs_input",
                detail="; ".join(question.field for question in result.clarification_questions),
            )
            return ParentState(request=enriched, runtime=runtime)

        enriched = self.planner.apply_default_assumptions(enriched)
        task_result = self.planner.plan_research(enriched)
        if task_result.research_task is None:
            runtime = self._runtime(
                state,
                node="clarify",
                status=WorkflowStatus.CLARIFYING,
                next_node=None,
                progress=0.05,
                event="needs_input",
                detail="无法生成查询计划",
            )
            return ParentState(request=enriched, runtime=runtime)
        runtime = self._runtime(
            state,
            node="clarify",
            status=WorkflowStatus.PLANNING,
            next_node="research",
            progress=0.1,
            detail=f"research task {task_result.research_task.task_id}",
        )
        return ParentState(
            request=enriched,
            research_task=task_result.research_task,
            runtime=runtime,
        )

    def _ask_clarification_node(self, state: ParentState) -> ParentState:
        request = _with_stored_answers(self.planner, state["request"])
        result = self.planner.clarify(request)
        if result.status is not AgentStatus.NEEDS_INPUT:
            runtime = self._runtime(
                state,
                node="ask_clarification",
                status=WorkflowStatus.CLARIFYING,
                next_node="clarify",
                progress=0.05,
                detail="需求已完整",
            )
            return ParentState(runtime=runtime)
        payload = interrupt(
            {
                "type": "clarification",
                "request_id": request.request_id,
                "questions": [
                    question.model_dump(mode="json") for question in result.clarification_questions
                ],
            }
        )
        updated = self.planner.apply_clarification_answers(
            request,
            payload,
            result.clarification_questions,
        )
        runtime = self._runtime(
            state,
            node="ask_clarification",
            status=WorkflowStatus.CLARIFYING,
            next_node="clarify",
            progress=0.05,
            event="answered",
            detail=f"clarification answers: {len(updated.clarification_answers)}",
        )
        return ParentState(request=updated, runtime=runtime)

    def _after_clarify(self, state: ParentState) -> str:
        runtime = state.get("runtime")
        if runtime is not None and runtime.next_node == "ask_clarification":
            return "ask_clarification"
        request = state.get("request")
        if request is not None and request.constraints.is_complete:
            if state.get("research_task") is not None:
                return "research"
            return END
        return "ask_clarification"


__all__ = ["ClarifyNodes"]
