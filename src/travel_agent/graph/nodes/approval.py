"""Approval request/decision nodes, routing and response parsing helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langgraph.graph import END
from langgraph.types import interrupt

from travel_agent.agents.planner import build_save_itinerary_params
from travel_agent.domain.enums import ApprovalDecision, ApprovalStatus, WorkflowStatus
from travel_agent.domain.models import (
    ApprovalRequest,
    ApprovalResponse,
    ApprovalState,
)
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


class ApprovalNodes(GraphNodeContext):
    """Approval node implementations mixed into the graph builder."""

    def _request_approval_node(self, state: ParentState) -> ParentState:
        itinerary = state.get("itinerary")
        if itinerary is None:
            runtime = self._runtime(
                state,
                node="request_approval",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.75,
                event="failed",
                detail="没有可审批的行程",
            )
            return ParentState(runtime=runtime)
        existing = state.get("approval")
        if existing is not None and existing.status is ApprovalStatus.REJECTED:
            round_no = min(existing.round + 1, existing.max_rounds)
        else:
            round_no = existing.round if existing is not None and existing.round >= 1 else 1
        feedback = existing.feedback if existing is not None else None
        output_root = self.output_dir if self.output_dir is not None else self.settings.output_dir
        params = build_save_itinerary_params(
            itinerary,
            output_dir=str(Path(output_root) / itinerary.trip_id),
        )
        request = ApprovalRequest(params=params, round=round_no)
        approval = ApprovalState(
            status=ApprovalStatus.PENDING,
            request=request,
            round=round_no,
            max_rounds=existing.max_rounds if existing is not None else 2,
            feedback=feedback,
        )
        runtime = self._runtime(
            state,
            node="request_approval",
            status=WorkflowStatus.AWAITING_APPROVAL,
            next_node="approval",
            progress=0.8,
            approval_rounds=round_no,
            revision=itinerary.revision,
            detail=f"save-itinerary approval round {round_no}",
        )
        return ParentState(approval=approval, runtime=runtime)

    def _approval_node(self, state: ParentState) -> ParentState:
        approval = state.get("approval")
        if approval is None or approval.request is None:
            runtime = self._runtime(
                state,
                node="approval",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.85,
                event="failed",
                detail="缺少审批请求",
            )
            return ParentState(runtime=runtime)
        request = approval.request
        payload = interrupt(
            {
                "type": "approval",
                "action": request.action,
                "approval_id": request.approval_id,
                "params": request.params.model_dump(mode="json"),
                "round": approval.round,
                "revision": request.params.revision,
            }
        )
        try:
            response = _parse_approval_response(payload, request)
        except Exception as exc:
            cancelled = approval.model_copy(
                update={"status": ApprovalStatus.CANCELLED, "granted_scopes": []}
            )
            runtime = self._runtime(
                state,
                node="approval",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.9,
                event="invalid_response",
                detail=str(exc),
            )
            return ParentState(approval=cancelled, runtime=runtime)

        if response.decision is ApprovalDecision.APPROVE:
            granted = list(response.granted_scopes) or [request.required_scope]
            if request.required_scope not in granted:
                granted.append(request.required_scope)
            response = response.model_copy(update={"granted_scopes": granted})
            new_approval = ApprovalState(
                status=ApprovalStatus.APPROVED,
                request=request,
                response=response,
                feedback=approval.feedback,
                round=approval.round,
                max_rounds=approval.max_rounds,
                granted_scopes=granted,
            )
            runtime = self._runtime(
                state,
                node="approval",
                status=WorkflowStatus.SAVING,
                next_node="save",
                progress=0.9,
                detail="approved itinerary:write",
            )
            return ParentState(approval=new_approval, runtime=runtime)

        if response.decision is ApprovalDecision.REJECT:
            new_approval = ApprovalState(
                status=ApprovalStatus.REJECTED,
                request=request,
                response=response,
                feedback=response.feedback,
                round=approval.round,
                max_rounds=approval.max_rounds,
                granted_scopes=[],
            )
            if approval.round >= approval.max_rounds:
                runtime = self._runtime(
                    state,
                    node="approval",
                    status=WorkflowStatus.BLOCKED,
                    next_node=None,
                    progress=0.9,
                    event="rejected",
                    detail="达到审批轮次上限",
                )
            else:
                runtime = self._runtime(
                    state,
                    node="approval",
                    status=WorkflowStatus.REPAIRING,
                    next_node="repair",
                    progress=0.85,
                    event="rejected",
                    detail=response.feedback,
                )
            return ParentState(approval=new_approval, runtime=runtime)

        new_approval = ApprovalState(
            status=ApprovalStatus.CANCELLED,
            request=request,
            response=response,
            feedback=approval.feedback,
            round=approval.round,
            max_rounds=approval.max_rounds,
            granted_scopes=[],
        )
        runtime = self._runtime(
            state,
            node="approval",
            status=WorkflowStatus.CANCELLED,
            next_node=None,
            progress=0.95,
            event="cancelled",
            detail="用户取消本次规划",
        )
        return ParentState(approval=new_approval, runtime=runtime)

    def _after_approval(self, state: ParentState) -> str:
        approval = state.get("approval")
        if approval is None:
            return END
        if approval.status is ApprovalStatus.APPROVED:
            return "save"
        if approval.status is ApprovalStatus.REJECTED and approval.round < approval.max_rounds:
            return "repair"
        return END


def _parse_approval_response(payload: object, request: ApprovalRequest) -> ApprovalResponse:
    """Normalize an interrupt resume payload into an ApprovalResponse."""

    if isinstance(payload, ApprovalResponse):
        return payload
    if isinstance(payload, ApprovalDecision):
        decision = payload
        feedback: str | None = None
        granted_scopes: list[str] = []
    elif isinstance(payload, str):
        decision = _coerce_decision(payload)
        feedback = None
        granted_scopes = []
    elif isinstance(payload, dict):
        data: dict[str, Any] = payload
        if "decision" not in data and isinstance(data.get("response"), dict):
            data = data["response"]
        decision = _coerce_decision(data.get("decision", data.get("action")))
        raw_feedback = data.get("feedback", data.get("comment", data.get("reason")))
        feedback = str(raw_feedback).strip() if raw_feedback is not None else None
        raw_scopes = data.get("granted_scopes", data.get("scopes", []))
        if isinstance(raw_scopes, list):
            granted_scopes = [str(scope) for scope in raw_scopes if str(scope).strip()]
        elif isinstance(raw_scopes, str) and raw_scopes.strip():
            granted_scopes = [raw_scopes.strip()]
        else:
            granted_scopes = []
    else:
        raise ValueError(f"不支持的审批响应类型: {type(payload).__name__}")

    if decision is ApprovalDecision.REJECT and not feedback:
        feedback = "用户驳回，请调整行程"
    if decision is ApprovalDecision.APPROVE and not granted_scopes:
        granted_scopes = [request.required_scope]
    return ApprovalResponse(
        approval_id=request.approval_id,
        decision=decision,
        feedback=feedback,
        granted_scopes=granted_scopes,
    )


def _coerce_decision(value: object) -> ApprovalDecision:
    """Convert a loose decision value into an ApprovalDecision enum."""

    if isinstance(value, ApprovalDecision):
        return value
    text = str(value).strip().lower()
    if text in {"approve", "approved", "批准", "同意"}:
        return ApprovalDecision.APPROVE
    if text in {"reject", "rejected", "驳回", "拒绝"}:
        return ApprovalDecision.REJECT
    if text in {"cancel", "cancelled", "canceled", "取消"}:
        return ApprovalDecision.CANCEL
    raise ValueError(f"无法识别的审批决定: {value!r}")


__all__ = [
    "ApprovalNodes",
    "_coerce_decision",
    "_parse_approval_response",
]
