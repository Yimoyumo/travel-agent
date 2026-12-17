"""Repair graph node and routing."""

from __future__ import annotations

from travel_agent.domain.enums import ApprovalStatus, WorkflowStatus
from travel_agent.domain.models import RuntimeState
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


class RepairNodes(GraphNodeContext):
    """Repair node implementation mixed into the graph builder."""

    def _repair_node(self, state: ParentState) -> ParentState:
        request = state["request"]
        existing = state.get("itinerary")
        next_revision = existing.revision + 1 if existing is not None else 1
        result = self.planner.prepare_repair(
            request,
            state.get("research_task"),
            state.get("validation"),
            state.get("approval"),
            list(state.get("evidence", [])),
            list(state.get("candidates", [])),
            next_revision=next_revision,
        )
        new_task = result.research_task or state.get("research_task")
        approval = state.get("approval")
        current = state.get("runtime") or RuntimeState()
        rejection = (
            approval is not None
            and approval.status is ApprovalStatus.REJECTED
            and bool(approval.feedback)
        )
        if rejection:
            runtime = self._runtime(
                state,
                node="repair",
                status=WorkflowStatus.REPAIRING,
                next_node="plan",
                progress=0.6,
                revision=next_revision,
                event="feedback",
                detail=approval.feedback if approval is not None else None,
            )
            return ParentState(research_task=new_task, runtime=runtime)
        if current.repair_count >= current.max_repairs:
            runtime = self._runtime(
                state,
                node="repair",
                status=WorkflowStatus.BLOCKED,
                next_node=None,
                progress=0.9,
                revision=next_revision,
                event="blocked",
                detail="达到自动修复上限",
            )
            return ParentState(research_task=new_task, runtime=runtime)
        needs_research = new_task is not None and bool(new_task.required_capabilities)
        runtime = self._runtime(
            state,
            node="repair",
            status=WorkflowStatus.REPAIRING,
            next_node="research" if needs_research else "plan",
            progress=0.6,
            revision=next_revision,
            repair_count=current.repair_count + 1,
            detail="; ".join(result.warnings[:2]),
        )
        return ParentState(research_task=new_task, runtime=runtime)

    def _after_repair(self, state: ParentState) -> str:
        task = state.get("research_task")
        if task is not None and task.required_capabilities:
            return "research"
        return "plan"


__all__ = ["RepairNodes"]
