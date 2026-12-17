"""Research graph node."""

from __future__ import annotations

from travel_agent.agents.planner import trip_id_for_request
from travel_agent.domain.enums import WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext, run_coroutine_sync
from travel_agent.tools.base import ToolContext


class ResearchNodes(GraphNodeContext):
    """Research node implementation mixed into the graph builder."""

    def _research_node(self, state: ParentState) -> ParentState:
        request = state["request"]
        task = state.get("research_task")
        if task is None:
            task_result = self.planner.plan_research(request)
            task = task_result.research_task
        if task is None:
            runtime = self._runtime(
                state,
                node="research",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.15,
                event="failed",
                detail="缺少 ResearchTask",
            )
            return ParentState(runtime=runtime)
        existing_itinerary = state.get("itinerary")
        trip_id = (
            existing_itinerary.trip_id
            if existing_itinerary is not None
            else trip_id_for_request(request)
        )
        context = ToolContext(
            trip_id=trip_id,
            node="research",
            caller="research",
            scopes=["travel:read"],
            metadata={"request_id": request.request_id},
        )
        result = run_coroutine_sync(self.research.run(task, context))
        runtime = self._runtime(
            state,
            node="research",
            status=WorkflowStatus.PLANNING,
            next_node="plan",
            progress=0.35,
            detail=(
                f"{result.status.value}; evidence={len(result.evidence)}; "
                f"candidates={len(result.candidates)}"
            ),
        )
        return ParentState(
            evidence=result.evidence,
            candidates=result.candidates,
            runtime=runtime,
        )


__all__ = ["ResearchNodes"]
