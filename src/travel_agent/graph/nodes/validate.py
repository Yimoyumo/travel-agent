"""Validation graph node and routing."""

from __future__ import annotations

from langgraph.graph import END

from travel_agent.domain.enums import ErrorLayer, ValidationStatus, WorkflowStatus
from travel_agent.domain.models import RuntimeState, ValidationIssue, ValidationReport
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext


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
        else:
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.BLOCKED,
                next_node=None,
                progress=0.9,
                revision=report.revision,
                event="blocked",
                detail=(
                    "validation blocked"
                    if report.status is ValidationStatus.BLOCKED
                    else "达到自动修复上限"
                ),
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
        if (
            report.status is ValidationStatus.NEEDS_REPAIR
            and runtime is not None
            and runtime.repair_count < runtime.max_repairs
        ):
            return "repair"
        return END


__all__ = ["ValidateNodes"]
