"""Planning graph node and routing."""

from __future__ import annotations

from langgraph.graph import END

from travel_agent.domain.enums import ValidationStatus, WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


class PlanNodes(GraphNodeContext):
    """Planning node implementation mixed into the graph builder."""

    def _plan_node(self, state: ParentState) -> ParentState:
        request = state["request"]
        task = state.get("research_task")
        if task is None:
            task = self.planner.plan_research(request).research_task
        if task is None:
            runtime = self._runtime(
                state,
                node="plan",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.45,
                event="failed",
                detail="缺少 ResearchTask，无法生成行程",
            )
            return ParentState(runtime=runtime)

        existing = state.get("itinerary")
        approval = state.get("approval")
        validation = state.get("validation")
        feedback = approval.feedback if approval is not None and approval.feedback else None
        actions: list[str] = []
        if validation is not None and validation.status is not ValidationStatus.PASS:
            actions.extend(validation.suggested_actions)
        if feedback is not None and feedback not in actions:
            actions.insert(0, feedback)
        if existing is None:
            revision = 1
            change_reason: str | None = None
        else:
            revision = existing.revision + 1
            change_reason = feedback or ("; ".join(actions) if actions else "定向修复")

        result = self.planner.generate_itinerary(
            request,
            task,
            list(state.get("evidence", [])),
            list(state.get("candidates", [])),
            revision=revision,
            change_reason=change_reason,
            feedback=feedback,
            repair_actions=actions,
            previous=existing,
        )
        if result.itinerary is None:
            runtime = self._runtime(
                state,
                node="plan",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.45,
                event="failed",
                detail="; ".join(result.warnings) or "行程生成失败",
            )
            return ParentState(runtime=runtime)
        runtime = self._runtime(
            state,
            node="plan",
            status=WorkflowStatus.SCHEDULING,
            next_node="enrich",
            progress=0.55,
            revision=result.itinerary.revision,
            detail=change_reason or f"revision {result.itinerary.revision}",
        )
        return ParentState(itinerary=result.itinerary, runtime=runtime)

    def _after_plan(self, state: ParentState) -> str:
        return "enrich" if state.get("itinerary") is not None else END


__all__ = ["PlanNodes"]
