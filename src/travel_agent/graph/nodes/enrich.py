"""Itinerary enrichment graph node and routing."""

from __future__ import annotations

from langgraph.graph import END

from travel_agent.domain.enums import WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext, run_coroutine_sync
from travel_agent.tools.base import ToolContext


class EnrichNodes(GraphNodeContext):
    """Enrichment node implementation mixed into the graph builder."""

    def _enrich_node(self, state: ParentState) -> ParentState:
        itinerary = state.get("itinerary")
        request = state["request"]
        if itinerary is None:
            runtime = self._runtime(
                state,
                node="enrich",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.6,
                event="failed",
                detail="没有可增强的行程",
            )
            return ParentState(runtime=runtime)
        context = ToolContext(
            trip_id=itinerary.trip_id,
            node="enrich",
            caller="research",
            scopes=["travel:read"],
            metadata={"request_id": request.request_id},
        )
        result = run_coroutine_sync(
            self.research.enrich_itinerary(
                itinerary,
                state.get("research_task"),
                list(state.get("evidence", [])),
                list(state.get("candidates", [])),
                context,
                request=request,
            )
        )
        leg_count = sum(len(day.transit_legs) for day in result.itinerary.days)
        runtime = self._runtime(
            state,
            node="enrich",
            status=WorkflowStatus.SCHEDULING,
            next_node="validate",
            progress=0.6,
            revision=result.itinerary.revision,
            detail=(
                f"transit_legs={leg_count}; evidence={len(result.evidence)}; "
                f"warnings={len(result.warnings)}"
            ),
        )
        return ParentState(
            itinerary=result.itinerary,
            evidence=result.evidence,
            runtime=runtime,
        )

    def _after_enrich(self, state: ParentState) -> str:
        return "validate" if state.get("itinerary") is not None else END


__all__ = ["EnrichNodes"]
