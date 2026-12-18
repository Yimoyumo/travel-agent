"""Graph and single-agent execution backends for evaluation tasks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langgraph.types import Command

from travel_agent.agents.planner import (
    PlannerAgent,
    build_save_itinerary_params,
    trip_id_for_request,
)
from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.config import Settings
from travel_agent.domain.enums import (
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
    TravelRequest,
)
from travel_agent.domain.protocols import ResearchResult
from travel_agent.domain.state import create_initial_state
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import (
    ParsedTaskRequest,
    RunObservation,
    TaskToolkit,
)
from travel_agent.evaluation.scenarios import (
    _duplicate_tool_calls,
    _tool_error_layers,
    build_task_toolkit,
)
from travel_agent.graph.builder import (
    TravelGraphBuilder,
    make_thread_config,
    run_coroutine_sync,
)
from travel_agent.services.validator import validate_itinerary
from travel_agent.tools import ToolContext

_AGENT_NODE_NAMES = frozenset(
    {"clarify", "ask_clarification", "research", "plan", "enrich", "validate", "repair"}
)

def _run_multi_agent(
    task: EvalTask,
    request: TravelRequest,
    parsed: ParsedTaskRequest,
    work_dir: Path,
) -> tuple[RunObservation, TaskToolkit]:
    toolkit = build_task_toolkit(task, request, work_dir)
    planner = PlannerAgent()
    validator = ValidatorAgent()
    research = ResearchAgent(toolkit.gateway)
    settings = Settings(
        checkpoint_db_path=str(work_dir / "checkpoints.sqlite"),
        output_dir=str(work_dir / "output"),
    )
    observation = RunObservation()
    with TravelGraphBuilder(
        gateway=toolkit.gateway,
        planner=planner,
        research=research,
        validator=validator,
        settings=settings,
        output_dir=str(work_dir / "output"),
        checkpoint_path=work_dir / "checkpoints.sqlite",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config(f"thread-eval-{task.id}")
        response: Any = graph.invoke(create_initial_state(request), config)
        approval_rounds = 0
        for _ in range(8):
            interrupts = response.get("__interrupt__") if isinstance(response, dict) else None
            if not interrupts:
                break
            first = interrupts[0]
            payload = getattr(first, "value", None)
            if not isinstance(payload, dict):
                observation.failure_detail = "无法解析图中断载荷"
                break
            kind = payload.get("type")
            if kind == "approval":
                approval_rounds += 1
                state_now = graph.get_state(config).values
                if observation.first_itinerary is None and state_now.get("itinerary") is not None:
                    observation.first_itinerary = state_now["itinerary"]
                if task.id == "backedge-01" and approval_rounds == 1:
                    feedback = (
                        parsed.rejection_feedback
                        or "酒店预算占比太高，请换成更经济的酒店并去掉一个付费景点"
                    )
                    response = graph.invoke(
                        Command(resume={"decision": "reject", "feedback": feedback}),
                        config,
                    )
                else:
                    params = payload.get("params")
                    if isinstance(params, dict):
                        toolkit.expected_approval["approval_id"] = str(
                            payload.get("approval_id", "")
                        )
                        toolkit.expected_approval["revision"] = str(
                            params.get("revision", "")
                        )
                    response = graph.invoke(
                        Command(resume={"decision": "approve"}),
                        config,
                    )
            elif kind == "clarification":
                observation.failure_detail = "有效任务意外进入澄清中断"
                break
            else:
                observation.failure_detail = f"未知中断类型: {kind}"
                break
        state = graph.get_state(config).values

    runtime = state.get("runtime")
    validation = state.get("validation")
    itinerary = state.get("itinerary")
    approval = state.get("approval")
    node_trace = list(runtime.node_trace) if runtime is not None else []
    validation_layers = (
        [issue.layer for issue in validation.hard_errors]
        if validation is not None
        else []
    )
    validation_history_layers = [
        layer for entry in node_trace for layer in entry.error_layers
    ]
    observed_layers = [
        *_tool_error_layers(toolkit),
        *validation_layers,
        *validation_history_layers,
    ]
    if task.id == "backedge-01" and approval_rounds >= 1:
        observed_layers.append(ErrorLayer.RESULT)

    if approval_rounds == 0 and runtime is not None:
        approval_rounds = runtime.approval_rounds
    repair_count = sum(1 for entry in node_trace if entry.node == "repair")
    agent_rounds = sum(1 for entry in node_trace if entry.node in _AGENT_NODE_NAMES)
    metrics = toolkit.gateway.metrics.summary()

    observation.final_status = runtime.status if runtime is not None else None
    observation.validation = validation
    observation.itinerary = itinerary
    observation.evidence = list(state.get("evidence", []))
    observation.candidates = list(state.get("candidates", []))
    observation.approval = approval
    observation.agent_rounds = agent_rounds
    observation.repair_count = repair_count
    observation.approval_rounds = approval_rounds
    observation.save_calls = len(toolkit.write_calls)
    observation.total_tokens = metrics.total_tokens
    observation.tool_calls = metrics.tool_calls
    observation.duplicate_tool_calls = _duplicate_tool_calls(toolkit)
    observation.observed_layers = observed_layers
    if observation.failure_detail is None and runtime is not None:
        if runtime.last_step == "validate" and runtime.status is WorkflowStatus.BLOCKED:
            observation.failure_detail = "达到自动修复上限或校验阻塞"
    return observation, toolkit


# ----------------------------------------------------------------------
# Single-agent monolithic baseline
# ----------------------------------------------------------------------
class SingleAgentExecutor:
    """One monolithic executor: clarify, query, plan and self-check in one pass.

    It reuses the same Fake Tools, PlannerAgent deterministic services and
    deterministic validation functions as the graph, but has no independent
    Validator agent gate and no repair back-edges.
    """

    def __init__(self) -> None:
        self.planner = PlannerAgent()

    def run(
        self,
        task: EvalTask,
        request: TravelRequest,
        parsed: ParsedTaskRequest,
        toolkit: TaskToolkit,
        work_dir: Path,
    ) -> RunObservation:
        """Execute one task through the single-agent baseline path."""
        observation = RunObservation()
        observation.agent_rounds = 1  # clarify / parse request

        plan = self.planner.plan_research(request)
        research_task = plan.research_task
        if research_task is None:
            observation.final_status = WorkflowStatus.FAILED
            observation.failure_detail = "单 Agent 无法生成查询计划"
            return observation
        context = ToolContext(
            trip_id=trip_id_for_request(request),
            node="research",
            caller="single_agent",
            scopes=["travel:read"],
            metadata={"request_id": request.request_id},
        )
        research_result: ResearchResult = run_coroutine_sync(
            ResearchAgent(toolkit.gateway).run(research_task, context)
        )
        observation.agent_rounds += 1  # query / research
        evidence = list(research_result.evidence)
        candidates = list(research_result.candidates)
        observation.evidence = evidence
        observation.candidates = candidates

        generated = self.planner.generate_itinerary(
            request,
            research_task,
            evidence,
            candidates,
        )
        observation.agent_rounds += 1  # schedule / plan
        itinerary = generated.itinerary
        if itinerary is None:
            observation.final_status = WorkflowStatus.FAILED
            observation.failure_detail = "单 Agent 无法生成行程"
            return observation
        observation.itinerary = itinerary
        observation.first_itinerary = itinerary

        self_check = validate_itinerary(
            itinerary,
            evidence=evidence,
            candidates=candidates,
            request=request,
        )
        observation.agent_rounds += 1  # self-check
        observation.validation = self_check
        observed_layers = [
            *_tool_error_layers(toolkit),
            *(issue.layer for issue in self_check.hard_errors),
        ]

        if self_check.status is not ValidationStatus.PASS:
            observation.final_status = WorkflowStatus.BLOCKED
            observation.failure_detail = (
                "; ".join(issue.message for issue in self_check.hard_errors[:2])
                or "单 Agent 自验未通过"
            )
            observation.observed_layers = observed_layers
            return observation

        output_dir = str(work_dir / "output" / itinerary.trip_id)
        params = build_save_itinerary_params(itinerary, output_dir=output_dir)
        approval_request = ApprovalRequest(params=params, round=1)
        observation.approval_rounds = 1
        observation.agent_rounds += 1  # approval handling

        if task.id == "backedge-01":
            feedback = (
                parsed.rejection_feedback
                or "酒店预算占比太高，请换成更经济的酒店并去掉一个付费景点"
            )
            observation.approval = ApprovalState(
                status=ApprovalStatus.REJECTED,
                request=approval_request,
                response=ApprovalResponse(
                    approval_id=approval_request.approval_id,
                    decision=ApprovalDecision.REJECT,
                    feedback=feedback,
                    granted_scopes=[],
                ),
                feedback=feedback,
                round=1,
                max_rounds=2,
                granted_scopes=[],
            )
            observation.final_status = WorkflowStatus.BLOCKED
            observation.failure_detail = "审批被驳回后单 Agent 基线未执行定向修复"
            observed_layers.append(ErrorLayer.RESULT)
            observation.observed_layers = observed_layers
            return observation

        toolkit.expected_approval["approval_id"] = approval_request.approval_id
        toolkit.expected_approval["revision"] = str(itinerary.revision)
        approval_response = ApprovalResponse(
            approval_id=approval_request.approval_id,
            decision=ApprovalDecision.APPROVE,
            granted_scopes=["itinerary:write"],
        )
        observation.approval = ApprovalState(
            status=ApprovalStatus.APPROVED,
            request=approval_request,
            response=approval_response,
            round=1,
            max_rounds=2,
            granted_scopes=["itinerary:write"],
        )
        save_context = ToolContext(
            trip_id=params.trip_id,
            node="save_itinerary",
            caller="single_agent",
            scopes=["travel:read", "itinerary:write"],
            approval_id=approval_request.approval_id,
            metadata={
                "request_id": request.request_id,
                "revision": params.revision,
                "itinerary": itinerary.model_dump(mode="json"),
                "evidence": [item.model_dump(mode="json") for item in evidence],
            },
        )
        tool_result = run_coroutine_sync(
            toolkit.gateway.execute(
                "save-itinerary",
                params.model_dump(mode="json"),
                save_context,
            )
        )
        observation.save_calls = len(toolkit.write_calls)
        if tool_result.success:
            observation.final_status = WorkflowStatus.COMPLETED
        else:
            observation.final_status = WorkflowStatus.FAILED
            error = tool_result.error
            observation.failure_detail = (
                f"{error.layer.value}/{error.code}: {error.message}"
                if error is not None
                else "写工具执行失败"
            )
        observation.observed_layers = observed_layers
        return observation


def _run_single_agent(
    task: EvalTask,
    request: TravelRequest,
    parsed: ParsedTaskRequest,
    work_dir: Path,
) -> tuple[RunObservation, TaskToolkit]:
    toolkit = build_task_toolkit(task, request, work_dir)
    executor = SingleAgentExecutor()
    observation = executor.run(task, request, parsed, toolkit, work_dir)
    metrics = toolkit.gateway.metrics.summary()
    observation.total_tokens = metrics.total_tokens
    observation.tool_calls = metrics.tool_calls
    observation.duplicate_tool_calls = _duplicate_tool_calls(toolkit)
    observation.save_calls = len(toolkit.write_calls)
    return observation, toolkit

__all__ = [
    "SingleAgentExecutor",
    "_run_multi_agent",
    "_run_single_agent",
]
