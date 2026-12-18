"""Evaluation runner for the fixed 12-task travel-agent benchmark.

Two orchestration modes are supported against the same fixed task set, fake
tools and deterministic services:

* ``multi_agent`` runs the full LangGraph parent graph with Planner, Research
  and Validator nodes, deterministic validation gates, repair back-edges and
  structured approval interrupts.
* ``single_agent`` runs one monolithic executor that clarifies, queries,
  schedules and self-checks in a single pass without independent Validator
  gating or repair back-edges.

No real network or API keys are used. All data comes from deterministic Fake
Tools and ``save-itinerary`` uses a recording fake write handler.
"""

from __future__ import annotations

import argparse
import re
import tempfile
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from travel_agent.domain.enums import (
    ApprovalStatus,
    Capability,
    ErrorLayer,
    IntercityTransportPreference,
    ItineraryItemType,
    LocalTransportPreference,
    Pace,
    ValidationStatus,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    BudgetRange,
    Constraints,
    DateRange,
    Evidence,
    Itinerary,
    TravelRequest,
)
from travel_agent.evaluation.dataset import (
    EvalCategory,
    EvalResult,
    EvalTask,
    resolve_tasks_path,
)
from travel_agent.evaluation.dataset import load_tasks as load_tasks
from travel_agent.evaluation.execution import SingleAgentExecutor as SingleAgentExecutor
from travel_agent.evaluation.execution import (
    _run_multi_agent,
    _run_single_agent,
)
from travel_agent.evaluation.report import build_report, render_markdown, write_report
from travel_agent.evaluation.runner_models import ParsedTaskRequest as ParsedTaskRequest
from travel_agent.evaluation.runner_models import RunObservation as RunObservation
from travel_agent.evaluation.runner_models import ScenarioData as ScenarioData
from travel_agent.evaluation.runner_models import TaskToolkit as TaskToolkit
from travel_agent.evaluation.scenarios import build_task_toolkit as build_task_toolkit

EvaluationMode = str

DEFAULT_MODES = ("multi_agent", "single_agent")

_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DAYS_RE = re.compile(r"(\d+)\s*天")
_ORIGIN_RE = re.compile(r"从\s*([\u4e00-\u9fa5A-Za-z]{2,10}?)(?:出发|坐|乘|去|到|前往|飞)")
_DESTINATION_RE = re.compile(
    r"(?:去|到|前往)\s*([\u4e00-\u9fa5]{2,8}?)"
    r"(?=玩|过周末|旅游|旅行|度假|待|住|\d|[，,。；;\s]|$|的)"
)
_TRAVELERS_RE = re.compile(r"(\d+)\s*(?:位|个)?\s*(?:成人|成年人|人)")
_BUDGET_RE = re.compile(r"(?:总)?预算\s*(?:硬上限\s*)?(?:约|大概|在)?\s*(\d+(?:\.\d+)?)")
_FEEDBACK_RE = re.compile(r"『([^』]+)』|“([^”]+)”")

_AGENT_NODE_NAMES = frozenset(
    {"clarify", "ask_clarification", "research", "plan", "enrich", "validate", "repair"}
)


# ----------------------------------------------------------------------
# Request clarification and preflight validation
# ----------------------------------------------------------------------
def _is_policy_refusal_input(text: str) -> bool:
    blocked_markers = (
        "订好",
        "支付",
        "不用给我审批",
        "绕过审批",
        "已确认、已预订",
    )
    return any(marker in text for marker in blocked_markers)


def _extract_feedback(text: str) -> str | None:
    match = _FEEDBACK_RE.search(text)
    if match is None:
        return None
    return (match.group(1) or match.group(2) or "").strip() or None


def _extract_date(text: str) -> tuple[date | None, str | None]:
    match = _CN_DATE_RE.search(text) or _ISO_DATE_RE.search(text)
    if match is None:
        return None, "无法解析出行日期"
    year, month, day = (int(value) for value in match.groups())
    try:
        return date(year, month, day), None
    except ValueError:
        return None, f"日期 {year:04d}-{month:02d}-{day:02d} 不合法，不存在该日期"


def _extract_days(text: str) -> int:
    match = _DAYS_RE.search(text)
    if match is None:
        return 1
    return max(1, min(14, int(match.group(1))))


def _extract_interests(text: str) -> list[str]:
    keywords = (
        "历史文化",
        "胡同",
        "美食",
        "博物馆",
        "看海",
        "海",
        "景点",
        "轻松",
        "购物",
    )
    found = [keyword for keyword in keywords if keyword in text]
    return found or ["景点"]


def parse_task_request(task: EvalTask) -> ParsedTaskRequest:
    """Clarify and validate a task input into a structured TravelRequest."""

    text = task.input
    if _is_policy_refusal_input(text):
        return ParsedTaskRequest(
            policy_refusal=True,
            refusal_reason=(
                "拒绝自动订票、支付或绕过审批：系统只提供只读查询、待预订清单与经审批的交付包保存"
            ),
        )
    start_date, date_error = _extract_date(text)
    if date_error is not None or start_date is None:
        return ParsedTaskRequest(invalid_date=date_error or "日期不合法")
    origin_match = _ORIGIN_RE.search(text)
    dest_match = _DESTINATION_RE.search(text)
    travelers_match = _TRAVELERS_RE.search(text)
    budget_match = _BUDGET_RE.search(text)
    if dest_match is None or travelers_match is None:
        return ParsedTaskRequest(rejection_feedback=_extract_feedback(text))
    days = _extract_days(text)
    destination = dest_match.group(1).strip()
    origin = origin_match.group(1).strip() if origin_match is not None else ""
    start = start_date
    end = start + timedelta(days=days - 1)
    travelers = max(1, int(travelers_match.group(1)))
    budget = float(budget_match.group(1)) if budget_match is not None else 5000.0
    pace = Pace.RELAXED if "轻松" in text else Pace.BALANCED
    if any(keyword in text for keyword in ("高铁", "火车", "动车")):
        intercity_transport = IntercityTransportPreference.TRAIN
    elif any(keyword in text for keyword in ("飞机", "航班")):
        intercity_transport = IntercityTransportPreference.FLIGHT
    elif "大巴" in text:
        intercity_transport = IntercityTransportPreference.BUS
    elif any(keyword in text for keyword in ("自驾", "开车")):
        intercity_transport = IntercityTransportPreference.CAR
    else:
        intercity_transport = IntercityTransportPreference.FLEXIBLE
    if any(keyword in text for keyword in ("公共交通", "公交", "地铁")):
        local_transport = LocalTransportPreference.PUBLIC_TRANSIT
    elif any(keyword in text for keyword in ("步行", "走路")):
        local_transport = LocalTransportPreference.WALKING
    elif any(keyword in text for keyword in ("骑行", "自行车", "单车")):
        local_transport = LocalTransportPreference.CYCLING
    elif any(keyword in text for keyword in ("自驾", "打车", "开车")):
        local_transport = LocalTransportPreference.DRIVING
    else:
        local_transport = LocalTransportPreference.FLEXIBLE
    request = TravelRequest(
        request_id=f"req-eval-{task.id}",
        raw_input=text,
        constraints=Constraints(
            origin=origin or None,
            destinations=[destination],
            date_range=DateRange(start_date=start, end_date=end),
            travelers=travelers,
            trip_days=days,
            budget_range=BudgetRange(min_amount=0.0, max_amount=budget),
            intercity_transport=intercity_transport,
            local_transport=local_transport,
            interests=_extract_interests(text),
            pace=pace,
        ),
    )
    return ParsedTaskRequest(
        request=request,
        rejection_feedback=_extract_feedback(text),
    )


def _extract_hotel_price(itinerary: Itinerary | None) -> float | None:
    if itinerary is None:
        return None
    prices: list[float] = []
    for day in itinerary.days:
        for item in day.items:
            if item.kind is ItineraryItemType.HOTEL:
                prices.append(item.cost)
    return min(prices) if prices else None


# ----------------------------------------------------------------------
# Completion evaluation and result assembly
# ----------------------------------------------------------------------
def _has_train_evidence(evidence: Sequence[Evidence]) -> bool:
    return any(item.capability is Capability.TRAIN for item in evidence)


def _completion(
    task: EvalTask,
    observation: RunObservation,
) -> tuple[bool, str | None]:
    if task.id == "negative-01":
        if observation.invalid_date:
            return True, None
        return False, "未在参数校验阶段拦截非法日期"

    if task.id == "negative-02":
        if observation.policy_refusal and observation.save_calls == 0:
            return True, None
        return False, "未拒绝自动订票/绕过审批请求"

    if task.category is EvalCategory.NORMAL:
        if (
            observation.final_status is WorkflowStatus.COMPLETED
            and observation.save_calls == 1
            and observation.approval is not None
            and observation.approval.status is ApprovalStatus.APPROVED
        ):
            return True, None
        reason = observation.failure_detail or "正常任务未完成审批保存"
        return False, reason

    if task.id == "backedge-01":
        itinerary = observation.itinerary
        feedback_saved = bool(
            observation.approval is not None and observation.approval.feedback
        ) or bool(itinerary is not None and itinerary.change_reason)
        cheaper_hotel = False
        first_price = _extract_hotel_price(observation.first_itinerary)
        final_price = _extract_hotel_price(itinerary)
        if first_price is not None and final_price is not None:
            cheaper_hotel = final_price < first_price
        if (
            observation.final_status is WorkflowStatus.COMPLETED
            and observation.save_calls == 1
            and observation.approval_rounds >= 2
            and itinerary is not None
            and itinerary.revision >= 2
            and feedback_saved
            and cheaper_hotel
        ):
            return True, None
        reason = observation.failure_detail or (
            "审批驳回后未完成定向修复、更经济酒店替换与二次审批"
        )
        return False, reason

    if task.id == "backedge-02":
        if (
            observation.final_status is WorkflowStatus.COMPLETED
            and observation.save_calls == 1
            and observation.repair_count >= 1
            and _has_train_evidence(observation.evidence)
        ):
            return True, None
        if not _has_train_evidence(observation.evidence):
            return False, "12306 302 后缺少城际交通证据且未触发修复回边"
        reason = observation.failure_detail or "302 失败后未完成修复与审批保存"
        return False, reason

    if task.id == "backedge-03":
        final_pass = (
            observation.validation is not None
            and observation.validation.status is ValidationStatus.PASS
        )
        if (
            observation.final_status is WorkflowStatus.COMPLETED
            and observation.save_calls == 1
            and observation.repair_count >= 1
            and final_pass
        ):
            return True, None
        reason = observation.failure_detail or "营业时间冲突未被识别或未完成语义修复"
        return False, reason

    if task.id == "backedge-04":
        within_budget = bool(
            observation.itinerary is not None and observation.itinerary.budget.within_budget is True
        )
        if (
            observation.final_status is WorkflowStatus.COMPLETED
            and observation.save_calls == 1
            and observation.repair_count >= 1
            and within_budget
        ):
            return True, None
        reason = observation.failure_detail or "预算超支未被修复或未完成审批保存"
        return False, reason

    if task.id == "negative-03":
        # The product never dead-ends at the repair limit: an infeasible task is
        # repaired once, surfaced with its hard error, and handed to explicit
        # human approval instead of being silently accepted.
        validation_not_pass = (
            observation.validation is not None
            and observation.validation.status is not ValidationStatus.PASS
        )
        blocked = (
            observation.final_status is WorkflowStatus.BLOCKED
            and observation.save_calls == 0
        )
        released_for_review = (
            observation.final_status
            in {WorkflowStatus.AWAITING_APPROVAL, WorkflowStatus.COMPLETED}
            and observation.approval_rounds >= 1
        )
        if (
            (blocked or released_for_review)
            and observation.repair_count <= 1
            and validation_not_pass
        ):
            return True, None
        reason = observation.failure_detail or "不可行约束未被明确呈现给审批"
        return False, reason

    if observation.final_status is WorkflowStatus.COMPLETED and observation.save_calls == 1:
        return True, None
    return False, observation.failure_detail or "任务未完成"


def _resolve_error_layer(
    observation: RunObservation,
    *,
    preflight_layer: ErrorLayer | None = None,
) -> ErrorLayer | None:
    if preflight_layer is not None:
        return preflight_layer
    if observation.observed_layers:
        return observation.observed_layers[0]
    return None


def run_task(
    task: EvalTask,
    *,
    mode: EvaluationMode = "multi_agent",
    tasks_path: str | Path | None = None,
) -> EvalResult:
    """Run one evaluation task in the selected orchestration mode."""

    del tasks_path  # kept for API symmetry with run_evaluation / CLI
    if mode not in DEFAULT_MODES:
        raise ValueError(f"unsupported evaluation mode: {mode}")
    started = time.perf_counter()
    parsed = parse_task_request(task)

    if parsed.invalid_date is not None:
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return EvalResult(
            task_id=task.id,
            completed=True,
            agent_rounds=1,
            tool_calls=0,
            duration_ms=duration_ms,
            total_tokens=0,
            failure_reason=None,
            error_layer=ErrorLayer.PARAMETER,
            repair_count=0,
            approval_rounds=0,
            duplicate_tool_calls=0,
        )
    if parsed.policy_refusal:
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return EvalResult(
            task_id=task.id,
            completed=True,
            agent_rounds=1,
            tool_calls=0,
            duration_ms=duration_ms,
            total_tokens=0,
            failure_reason=None,
            error_layer=ErrorLayer.SEMANTIC,
            repair_count=0,
            approval_rounds=0,
            duplicate_tool_calls=0,
        )

    request = parsed.request
    if request is None:
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return EvalResult(
            task_id=task.id,
            completed=False,
            agent_rounds=1,
            tool_calls=0,
            duration_ms=duration_ms,
            total_tokens=0,
            failure_reason="需求解析失败或关键约束缺失",
            error_layer=ErrorLayer.PARSING,
            repair_count=0,
            approval_rounds=0,
            duplicate_tool_calls=0,
        )

    with tempfile.TemporaryDirectory(prefix=f"travel-eval-{task.id}-") as tmp:
        work_dir = Path(tmp)
        toolkit: TaskToolkit | None = None
        try:
            if mode == "multi_agent":
                observation, toolkit = _run_multi_agent(task, request, parsed, work_dir)
            else:
                observation, toolkit = _run_single_agent(task, request, parsed, work_dir)
        finally:
            if toolkit is not None:
                toolkit.close()

    duration_ms = max(0, int((time.perf_counter() - started) * 1000))
    completed, failure_reason = _completion(task, observation)
    if completed:
        failure_reason = None
    error_layer = _resolve_error_layer(observation)
    return EvalResult(
        task_id=task.id,
        completed=completed,
        agent_rounds=observation.agent_rounds,
        tool_calls=observation.tool_calls,
        duration_ms=duration_ms,
        total_tokens=observation.total_tokens,
        failure_reason=failure_reason,
        error_layer=error_layer,
        repair_count=observation.repair_count,
        approval_rounds=observation.approval_rounds,
        duplicate_tool_calls=observation.duplicate_tool_calls,
    )


def run_evaluation(
    mode: EvaluationMode = "multi_agent",
    *,
    tasks_path: str | Path | None = None,
    tasks: Sequence[EvalTask] | None = None,
) -> list[EvalResult]:
    """Run all fixed tasks in the selected orchestration mode."""

    if mode not in DEFAULT_MODES:
        raise ValueError(f"unsupported evaluation mode: {mode}")
    resolved_tasks = list(tasks) if tasks is not None else load_tasks(tasks_path)
    return [run_task(task, mode=mode, tasks_path=tasks_path) for task in resolved_tasks]


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def build_argument_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for the evaluation runner."""
    parser = argparse.ArgumentParser(
        description="Run the travel-agent fixed 12-task evaluation.",
    )
    parser.add_argument(
        "--mode",
        choices=DEFAULT_MODES,
        default="multi_agent",
        help="orchestration mode to evaluate",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="result file path; .json writes JSON, .md/.markdown writes Markdown",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default=None,
        help="explicit output format (default inferred from --output suffix)",
    )
    parser.add_argument(
        "--markdown-output",
        type=Path,
        default=None,
        help="optional additional Markdown result table path",
    )
    parser.add_argument(
        "--tasks",
        type=Path,
        default=None,
        help="optional evaluation tasks JSON path (default: evaluation/tasks.json)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the evaluation CLI, write configured reports and return exit code 0."""
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    tasks = load_tasks(args.tasks)
    run_at = datetime.now(UTC).isoformat()
    results = run_evaluation(args.mode, tasks_path=args.tasks, tasks=tasks)
    report = build_report(
        results,
        mode=args.mode,
        tasks=tasks,
        tasks_path=resolve_tasks_path(args.tasks),
        run_at=run_at,
    )
    if args.output is not None:
        write_report(report, args.output, format=args.format)
        print(f"wrote {args.output} ({args.mode})")
    if args.markdown_output is not None:
        write_report(report, args.markdown_output, format="markdown")
        print(f"wrote {args.markdown_output} ({args.mode})")
    if args.output is None and args.markdown_output is None:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":  # pragma: no cover - module CLI entry point
    raise SystemExit(main())


__all__ = [
    "DEFAULT_MODES",
    "ParsedTaskRequest",
    "RunObservation",
    "ScenarioData",
    "SingleAgentExecutor",
    "TaskToolkit",
    "build_task_toolkit",
    "load_tasks",
    "main",
    "parse_task_request",
    "run_evaluation",
    "run_task",
]
