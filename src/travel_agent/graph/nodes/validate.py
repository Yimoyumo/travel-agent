"""Validation graph node and routing."""

from __future__ import annotations

from langgraph.graph import END

from travel_agent.domain.enums import ErrorLayer, ValidationStatus, WorkflowStatus
from travel_agent.domain.models import (
    Itinerary,
    RuntimeState,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


def _with_validation_notice(itinerary: Itinerary, notice: str) -> Itinerary:
    """Attach a repair-limit notice to risks and pending confirmations."""

    risks = list(itinerary.risks)
    if notice not in risks:
        risks.append(notice)
    pending = list(itinerary.pending_confirmations)
    if notice not in pending:
        pending.append(notice)
    return itinerary.model_copy(
        update={"risks": risks, "pending_confirmations": pending}
    )


class ValidateNodes(GraphNodeContext):
    """Validation node implementation mixed into the graph builder."""

    def _validate_node(self, state: ParentState) -> ParentState:
        itinerary = state.get("itinerary")
        request = state["request"]
        if itinerary is None:
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.65,
                event="failed",
                detail="没有可校验的行程",
            )
            return ParentState(runtime=runtime)
        result = self.validator.review(
            itinerary,
            list(state.get("evidence", [])),
            list(state.get("candidates", [])),
            request,
        )
        report = result.validation
        if report is None:
            report = ValidationReport(
                status=ValidationStatus.BLOCKED,
                revision=itinerary.revision,
                hard_errors=[
                    ValidationIssue(
                        code="validator_no_report",
                        message="校验 Agent 未返回 ValidationReport",
                        layer=result.errors[0].layer if result.errors else ErrorLayer.SEMANTIC,
                        suggested_fix="重新执行校验",
                    )
                ],
            )
        current = state.get("runtime") or RuntimeState()
        issue_layers = [issue.layer for issue in report.hard_errors]
        if report.status is ValidationStatus.PASS:
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.VALIDATING,
                next_node="request_approval",
                progress=0.7,
                revision=report.revision,
                detail="validation pass",
                error_layers=issue_layers,
            )
        elif (
            report.status is ValidationStatus.NEEDS_REPAIR
            and current.repair_count < current.max_repairs
        ):
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.VALIDATING,
                next_node="repair",
                progress=0.7,
                revision=report.revision,
                event="needs_repair",
                detail="; ".join(report.suggested_actions[:2]),
                error_layers=issue_layers,
            )
        elif report.status is ValidationStatus.NEEDS_REPAIR and all(
            issue.layer is ErrorLayer.SEMANTIC for issue in report.hard_errors
        ):
            # Only semantic issues may be waived by a human approval. Budget,
            # scheduling and other deterministic hard gates stay blocking.
            notice = (
                f"已达到自动修复上限（{current.max_repairs} 轮），仍有 "
                f"{len(report.hard_errors)} 个语义类硬约束问题未解决，"
                "已自动放行至人工审批，请逐项确认后再决定是否批准。"
            )
            return ParentState(
                itinerary=_with_validation_notice(itinerary, notice),
                validation=report,
                runtime=self._runtime(
                    state,
                    node="validate",
                    status=WorkflowStatus.VALIDATING,
                    next_node="request_approval",
                    progress=0.7,
                    revision=report.revision,
                    event="repair_limit_reached",
                    detail=notice,
                    error_layers=issue_layers,
                ),
            )
        else:
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.BLOCKED,
                next_node=None,
                progress=0.9,
                revision=report.revision,
                event="blocked",
                detail="validation blocked",
                error_layers=issue_layers,
            )
        return ParentState(validation=report, runtime=runtime)

    def _after_validate(self, state: ParentState) -> str:
        report = state.get("validation")
        if report is None:
            return END
        if report.status is ValidationStatus.PASS:
            return "request_approval"
        runtime = state.get("runtime")
        if report.status is ValidationStatus.NEEDS_REPAIR:
            if runtime is not None and runtime.repair_count < runtime.max_repairs:
                return "repair"
            if runtime is not None and runtime.next_node == "request_approval":
                return "request_approval"
        return END


__all__ = ["ValidateNodes"]
