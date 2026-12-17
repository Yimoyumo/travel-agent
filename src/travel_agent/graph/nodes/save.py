"""Save graph node for the approved itinerary write tool."""

from __future__ import annotations

import json

from travel_agent.domain.enums import ApprovalDecision, ApprovalStatus, WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext, run_coroutine_sync
from travel_agent.tools.base import ToolContext, ToolResult


class SaveNodes(GraphNodeContext):
    """Save node implementation mixed into the graph builder."""

    def _save_node(self, state: ParentState) -> ParentState:
        itinerary = state.get("itinerary")
        approval = state.get("approval")
        request = state["request"]
        if (
            itinerary is None
            or approval is None
            or approval.status is not ApprovalStatus.APPROVED
            or approval.request is None
            or approval.response is None
            or approval.response.decision is not ApprovalDecision.APPROVE
        ):
            runtime = self._runtime(
                state,
                node="save",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.95,
                event="blocked",
                detail="未获得有效审批，禁止执行写工具",
            )
            return ParentState(runtime=runtime)
        params = approval.request.params
        if params.revision != itinerary.revision:
            runtime = self._runtime(
                state,
                node="save",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.95,
                event="blocked",
                detail=f"审批版本 {params.revision} 与当前行程版本 {itinerary.revision} 不一致",
            )
            return ParentState(runtime=runtime)

        scopes = list(dict.fromkeys(["travel:read", *approval.granted_scopes]))
        context = ToolContext(
            trip_id=params.trip_id,
            node="save_itinerary",
            caller="planner",
            scopes=scopes,
            approval_id=approval.request.approval_id,
            metadata={
                "request_id": request.request_id,
                "revision": params.revision,
                "itinerary": itinerary.model_dump(mode="json"),
                "evidence": [
                    item.model_dump(mode="json") for item in state.get("evidence", [])
                ],
            },
        )
        result: ToolResult = run_coroutine_sync(
            self.gateway.execute(
                self.write_tool_name,
                params.model_dump(mode="json"),
                context,
            )
        )
        if result.success:
            data_text = json.dumps(
                result.data,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            detail = (
                "idempotent_replay"
                if result.idempotent_replay
                else f"saved {data_text[:240]}"
            )
            runtime = self._runtime(
                state,
                node="save",
                status=WorkflowStatus.COMPLETED,
                next_node=None,
                progress=1.0,
                revision=itinerary.revision,
                event="completed",
                detail=detail,
            )
        else:
            error = result.error
            runtime = self._runtime(
                state,
                node="save",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.95,
                revision=itinerary.revision,
                event="failed",
                detail=(
                    f"{error.layer.value}/{error.code}: {error.message}"
                    if error is not None
                    else "写工具执行失败"
                ),
            )
        return ParentState(runtime=runtime)


__all__ = ["SaveNodes"]
