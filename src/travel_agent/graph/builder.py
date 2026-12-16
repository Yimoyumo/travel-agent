"""LangGraph parent graph: clarify → research → plan → validate → approval → save."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from travel_agent.agents.planner import (
    PlannerAgent,
    build_save_itinerary_params,
    trip_id_for_request,
)
from travel_agent.agents.protocols import PlannerLike, ResearchLike, ValidatorLike
from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.domain.enums import (
    AgentStatus,
    ApprovalDecision,
    ApprovalStatus,
    ErrorLayer,
    ValidationStatus,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    ApprovalRequest,
    ApprovalResponse,
    ApprovalState,
    NodeTrace,
    RuntimeState,
    ValidationIssue,
    ValidationReport,
    utc_now,
)
from travel_agent.domain.state import ParentState
from travel_agent.services.checkpoint import open_sqlite_checkpointer
from travel_agent.tools.base import ToolContext, ToolResult
from travel_agent.tools.gateway import ToolGateway

T = TypeVar("T")


def run_coroutine_sync(coro: Coroutine[Any, Any, T]) -> T:
    """Run an async gateway/agent call from a synchronous LangGraph node."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    result_box: list[T] = []
    error_box: list[BaseException] = []

    def _runner() -> None:
        try:
            result_box.append(asyncio.run(coro))
        except BaseException as exc:  # pragma: no cover - propagated below
            error_box.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join()
    if error_box:
        raise error_box[0]
    if not result_box:
        raise RuntimeError("async worker returned no result")
    return result_box[0]


def make_thread_config(thread_id: str) -> RunnableConfig:
    """Build a LangGraph config for one checkpoint thread."""

    return {"configurable": {"thread_id": thread_id}}


class TravelGraphBuilder:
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
        self.research: ResearchLike = (
            research if research is not None else ResearchAgent(gateway)
        )
        self.validator: ValidatorLike = validator if validator is not None else ValidatorAgent()
        self.write_tool_name = write_tool_name
        self.settings = settings if settings is not None else default_settings
        self.output_dir = output_dir
        self._owned_connection: sqlite3.Connection | None = None
        if checkpointer is not None:
            self.checkpointer: BaseCheckpointSaver[Any] = checkpointer
        else:
            path = (
                checkpoint_path
                if checkpoint_path is not None
                else self.settings.checkpoint_db_path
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
        graph.add_node("clarify", self._clarify_node)
        graph.add_node("ask_clarification", self._ask_clarification_node)
        graph.add_node("research", self._research_node)
        graph.add_node("plan", self._plan_node)
        graph.add_node("enrich", self._enrich_node)
        graph.add_node("validate", self._validate_node)
        graph.add_node("repair", self._repair_node)
        graph.add_node("request_approval", self._request_approval_node)
        graph.add_node("approval", self._approval_node)
        graph.add_node("save", self._save_node)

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

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _runtime(
        self,
        state: ParentState,
        *,
        node: str,
        status: WorkflowStatus,
        next_node: str | None,
        progress: float,
        event: str = "completed",
        detail: str | None = None,
        repair_count: int | None = None,
        approval_rounds: int | None = None,
        revision: int | None = None,
    ) -> RuntimeState:
        current = state.get("runtime") or RuntimeState()
        trace = NodeTrace(
            node=node,
            event=event,
            timestamp=utc_now(),
            detail=detail,
        )
        updates: dict[str, Any] = {
            "status": status,
            "next_node": next_node,
            "last_step": node,
            "progress": progress,
            "updated_at": utc_now(),
            "node_trace": [*current.node_trace, trace],
        }
        if repair_count is not None:
            updates["repair_count"] = repair_count
        if approval_rounds is not None:
            updates["approval_rounds"] = approval_rounds
        if revision is not None:
            updates["revision"] = revision
        return current.model_copy(update=updates)

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------
    def _clarify_node(self, state: ParentState) -> ParentState:
        request = state["request"]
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
                detail="; ".join(
                    question.field for question in result.clarification_questions
                ),
            )
            return ParentState(request=enriched, runtime=runtime)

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
        request = state["request"]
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
                    question.model_dump(mode="json")
                    for question in result.clarification_questions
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
        if report.status is ValidationStatus.PASS:
            runtime = self._runtime(
                state,
                node="validate",
                status=WorkflowStatus.VALIDATING,
                next_node="request_approval",
                progress=0.7,
                revision=report.revision,
                detail="validation pass",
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


def _parse_approval_response(payload: object, request: ApprovalRequest) -> ApprovalResponse:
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
    "TravelGraphBuilder",
    "make_thread_config",
    "run_coroutine_sync",
]
