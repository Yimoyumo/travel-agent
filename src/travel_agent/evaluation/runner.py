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
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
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
    AgentStatus,
    ApprovalDecision,
    ApprovalStatus,
    CandidateType,
    Capability,
    ErrorLayer,
    ItineraryItemType,
    Pace,
    ValidationStatus,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    ApprovalRequest,
    ApprovalResponse,
    ApprovalState,
    BudgetRange,
    Candidate,
    Constraints,
    DateRange,
    Evidence,
    EvidenceGap,
    Itinerary,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.domain.protocols import AgentError, AgentResult, ResearchResult, ResearchTask
from travel_agent.domain.state import create_initial_state
from travel_agent.evaluation.dataset import (
    EvalCategory,
    EvalResult,
    EvalTask,
    load_tasks,
    resolve_tasks_path,
)
from travel_agent.evaluation.report import build_report, render_markdown, write_report
from travel_agent.graph.builder import (
    TravelGraphBuilder,
    make_thread_config,
    run_coroutine_sync,
)
from travel_agent.services.validator import validate_itinerary
from travel_agent.tools import (
    FakeTool,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
    register_write_tool,
)

EvaluationMode = str

DEFAULT_MODES = ("multi_agent", "single_agent")

_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DAYS_RE = re.compile(r"(\d+)\s*天")
_ORIGIN_RE = re.compile(
    r"从\s*([\u4e00-\u9fa5A-Za-z]{2,10}?)(?:出发|坐|乘|去|到|前往|飞)"
)
_DESTINATION_RE = re.compile(
    r"(?:去|到|前往)\s*([\u4e00-\u9fa5]{2,8}?)"
    r"(?=玩|过周末|旅游|旅行|度假|待|住|\d|[，,。；;\s]|$|的)"
)
_TRAVELERS_RE = re.compile(r"(\d+)\s*(?:位|个)?\s*(?:成人|成年人|人)")
_BUDGET_RE = re.compile(
    r"(?:总)?预算\s*(?:硬上限\s*)?(?:约|大概|在)?\s*(\d+(?:\.\d+)?)"
)
_FEEDBACK_RE = re.compile(r"『([^』]+)』|“([^”]+)”")

_AGENT_NODE_NAMES = frozenset(
    {"clarify", "ask_clarification", "research", "plan", "validate", "repair"}
)


@dataclass(frozen=True)
class ScenarioData:
    """Deterministic fake-tool payloads for one evaluation task."""

    destination: str
    train_responses: list[Any]
    poi_responses: list[Any]
    hotel_responses: list[Any]
    train_max_retries: int = 0


@dataclass
class ParsedTaskRequest:
    """Result of deterministic clarification/parameter validation."""

    request: TravelRequest | None = None
    invalid_date: str | None = None
    policy_refusal: bool = False
    refusal_reason: str | None = None
    rejection_feedback: str | None = None


@dataclass
class TaskToolkit:
    """Fake tools, gateway and mutable approval verifier for one task run."""

    tools: dict[str, FakeTool]
    registry: ToolRegistry
    gateway: ToolGateway
    expected_approval: dict[str, str]
    write_calls: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RunObservation:
    """Normalized run facts used for metrics and completion checks."""

    final_status: WorkflowStatus | None = None
    validation: ValidationReport | None = None
    itinerary: Itinerary | None = None
    first_itinerary: Itinerary | None = None
    evidence: list[Evidence] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    approval: ApprovalState | None = None
    agent_rounds: int = 0
    repair_count: int = 0
    approval_rounds: int = 0
    save_calls: int = 0
    total_tokens: int = 0
    tool_calls: int = 0
    duplicate_tool_calls: int = 0
    observed_layers: list[ErrorLayer] = field(default_factory=list)
    failure_detail: str | None = None
    invalid_date: str | None = None
    policy_refusal: bool = False
    refusal_reason: str | None = None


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
                "拒绝自动订票、支付或绕过审批：系统只提供只读查询、"
                "待预订清单与经审批的交付包保存"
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
    request = TravelRequest(
        request_id=f"req-eval-{task.id}",
        raw_input=text,
        constraints=Constraints(
            origin=origin or None,
            destinations=[destination],
            date_range=DateRange(start_date=start, end_date=end),
            travelers=travelers,
            budget_range=BudgetRange(min_amount=0.0, max_amount=budget),
            interests=_extract_interests(text),
            pace=pace,
        ),
    )
    return ParsedTaskRequest(
        request=request,
        rejection_feedback=_extract_feedback(text),
    )


# ----------------------------------------------------------------------
# Scenario data and fake tool wiring
# ----------------------------------------------------------------------
def _fail_302(params: dict[str, Any], context: ToolContext) -> Any:
    del params, context
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.EXECUTION,
            code="upstream_302",
            message="12306 返回 302 重定向，无法获取实时车次",
            retryable=True,
            details={"status_code": 302, "provider": "12306"},
        )
    )


def _poi(
    poi_id: str,
    name: str,
    price: float,
    city: str,
    *,
    lng: float,
    lat: float,
    opening_hours: str = "09:00-18:00",
    summary: str = "",
) -> dict[str, Any]:
    return {
        "id": poi_id,
        "name": name,
        "price": price,
        "city": city,
        "lng": lng,
        "lat": lat,
        "opening_hours": opening_hours,
        "summary": summary or f"{city} {name}",
    }


def _train(train_id: str, train_no: str, name: str, price: float, city: str) -> dict[str, Any]:
    return {
        "id": train_id,
        "train_no": train_no,
        "name": name,
        "price": price,
        "city": city,
    }


def _hotel(hotel_id: str, name: str, price: float, city: str) -> dict[str, Any]:
    return {"id": hotel_id, "name": name, "price": price, "city": city}


def _scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData:
    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    budget = (
        request.constraints.budget_range.max_amount
        if request.constraints.budget_range is not None
        else 5000.0
    )
    coords = (120.15, 30.28)
    if task.id == "normal-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "南锣鼓巷", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("bj-qianmen", "前门酒店", 800, dest),
                    _hotel("bj-wangfujing", "王府井客栈", 900, dest),
                ]
            ],
        )
    if task.id == "normal-02":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("hz-hubin", "湖滨酒店", 420, dest),
                    _hotel("hz-xihu", "西湖酒店", 480, dest),
                ]
            ],
        )
    if task.id == "normal-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g8501", "G8501", f"G8501 {origin}→{dest}", 154, dest)]],
            poi_responses=[
                [
                    _poi("cd-kuanzhai", "宽窄巷子", 0, dest, lng=104.05, lat=30.66),
                    _poi("cd-wuhouci", "武侯祠", 50, dest, lng=104.04, lat=30.64),
                    _poi("cd-jinli", "锦里", 0, dest, lng=104.04, lat=30.64),
                ]
            ],
            hotel_responses=[[_hotel("cd-chunxi", "春熙路酒店", 600, dest)]],
        )
    if task.id == "normal-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g1901", "G1901", f"G1901 {origin}→{dest}", 229, dest)]],
            poi_responses=[
                [
                    _poi("xa-bingmayong", "兵马俑", 120, dest, lng=109.27, lat=34.38,
                         opening_hours="08:30-17:00"),
                    _poi("xa-chengqiang", "西安城墙", 54, dest, lng=108.94, lat=34.26),
                    _poi("xa-dayanta", "大雁塔", 40, dest, lng=108.96, lat=34.22),
                ]
            ],
            hotel_responses=[[_hotel("xa-zhonglou", "钟楼酒店", 650, dest)]],
        )
    if task.id == "normal-05":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-d6201", "D6201", f"D6201 {origin}→{dest}", 85, dest)]],
            poi_responses=[
                [
                    _poi("xm-gulangyu", "鼓浪屿", 35, dest, lng=118.07, lat=24.45),
                    _poi("xm-huandao", "环岛路", 0, dest, lng=118.12, lat=24.44),
                ]
            ],
            hotel_responses=[[_hotel("xm-haibian", "海边酒店", 480, dest)]],
        )
    if task.id == "backedge-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                    _poi("hz-songcheng", "宋城", 300, dest, lng=120.09, lat=30.17),
                ]
            ],
            hotel_responses=[
                [_hotel("hz-lux", "西湖奢华酒店", 2200, dest)],
                [_hotel("hz-eco", "经济型酒店", 500, dest)],
            ],
        )
    if task.id == "backedge-02":
        good = [_train("train-g7001", "G7001", f"G7001 {origin}→{dest}", 134, dest)]
        return ScenarioData(
            destination=dest,
            train_responses=[_fail_302, _fail_302, good],
            train_max_retries=1,
            poi_responses=[
                [
                    _poi("nj-zhongshan", "中山陵", 0, dest, lng=118.85, lat=32.06),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04),
                ]
            ],
            hotel_responses=[[_hotel("nj-xinjiekou", "新街口酒店", 500, dest)]],
        )
    if task.id == "backedge-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7002", "G7002", f"G7002 {origin}→{dest}", 140, dest)]],
            poi_responses=[
                [
                    _poi("nj-museum", "南京博物院", 0, dest, lng=118.82, lat=32.04,
                         opening_hours="09:00-11:00"),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04,
                         opening_hours="08:30-17:00"),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02,
                         opening_hours="09:00-22:00"),
                ],
                [
                    _poi("nj-zhongshanling", "中山陵", 0, dest, lng=118.85, lat=32.06,
                         opening_hours="08:30-17:00"),
                    _poi("nj-liuchao", "六朝博物馆", 0, dest, lng=118.81, lat=32.04,
                         opening_hours="09:00-17:00"),
                ],
            ],
            hotel_responses=[[_hotel("nj-jinling", "金陵酒店", 450, dest)]],
        )
    if task.id == "backedge-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "胡同", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [_hotel("bj-lux", "王府井豪华酒店", 5000, dest)],
                [_hotel("bj-budget", "前门经济酒店", 500, dest)],
            ],
        )
    if task.id == "negative-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-z164", "Z164", f"Z164 {origin}→{dest}", 1200, dest)]],
            poi_responses=[
                [
                    _poi("ls-budala", "布达拉宫", 200, dest, lng=91.12, lat=29.66,
                         opening_hours="09:00-17:00"),
                    _poi("ls-dazhaosi", "大昭寺", 85, dest, lng=91.13, lat=29.65),
                    _poi("ls-bakuo", "八廓街", 0, dest, lng=91.13, lat=29.65),
                ]
            ],
            hotel_responses=[[_hotel("ls-hotel", "拉萨酒店", max(800.0, budget), dest)]],
        )
    return ScenarioData(
        destination=dest,
        train_responses=[[_train("train-generic", "G100", f"G100 {origin}→{dest}", 200, dest)]],
        poi_responses=[
            [
                _poi("generic-1", f"{dest}博物馆", 0, dest, lng=coords[0], lat=coords[1]),
                _poi("generic-2", f"{dest}老街", 30, dest, lng=coords[0] + 0.01, lat=coords[1]),
            ]
        ],
        hotel_responses=[[_hotel("generic-hotel", f"{dest}酒店", 400, dest)]],
    )


def build_task_toolkit(task: EvalTask, request: TravelRequest, work_dir: Path) -> TaskToolkit:
    """Build fake tools, gateway and fake write handler for one task."""

    scenario = _scenario_for(task, request)
    dest = scenario.destination
    train = make_fake_tool(
        name="search-trains",
        capability=Capability.TRAIN,
        properties={
            "origin": {"type": "string"},
            "destination": {"type": "string"},
            "date": {"type": "string"},
            "seat_type": {"type": "string"},
        },
        required=["origin", "destination", "date"],
        responses=scenario.train_responses,
        default_response=scenario.train_responses[-1],
        max_retries=scenario.train_max_retries,
    )
    poi = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={
            "city": {"type": "string"},
            "keyword": {"type": "string"},
            "radius": {"type": "integer"},
        },
        required=["city", "keyword"],
        responses=scenario.poi_responses,
        default_response=scenario.poi_responses[-1],
        max_retries=0,
    )
    weather = make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        properties={
            "city": {"type": "string"},
            "start_date": {"type": "string"},
            "days": {"type": "integer"},
        },
        required=["city", "start_date", "days"],
        default_response={"city": dest, "condition": "晴", "temperature": 12},
        max_retries=0,
    )
    hotel = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={
            "city": {"type": "string"},
            "check_in": {"type": "string"},
            "check_out": {"type": "string"},
            "guests": {"type": "integer"},
        },
        required=["city", "check_in", "check_out", "guests"],
        responses=scenario.hotel_responses,
        default_response=scenario.hotel_responses[-1],
        max_retries=0,
    )
    route_point: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "lng": {"type": "number"},
            "lat": {"type": "number"},
        },
        "additionalProperties": False,
    }
    route = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": route_point,
            "destination": route_point,
            "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
        },
        required=["origin", "destination", "mode"],
        default_response=[],
        max_retries=0,
    )
    ticket = make_fake_tool(
        name="search-tickets",
        capability=Capability.TICKET,
        properties={
            "poi_id": {"type": "string"},
            "date": {"type": "string"},
            "quantity": {"type": "integer", "minimum": 1},
        },
        required=["poi_id", "date", "quantity"],
        default_response=[],
        max_retries=0,
    )
    web = make_fake_tool(
        name="search-web",
        capability=Capability.WEB,
        properties={
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1},
        },
        required=["query"],
        default_response=[],
        max_retries=0,
    )
    tools: dict[str, FakeTool] = {
        "search-trains": train,
        "search-pois": poi,
        "search-weather": weather,
        "search-hotels": hotel,
        "search-route": route,
        "search-tickets": ticket,
        "search-web": web,
    }
    registry = ToolRegistry()
    for tool in tools.values():
        registry.register(tool.spec, tool)

    write_calls: list[dict[str, Any]] = []

    def fake_write_handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        del context
        write_calls.append(dict(params))
        return {
            "saved": True,
            "trip_id": params.get("trip_id"),
            "revision": params.get("revision"),
            "files": ["itinerary.md", "trip.json", "manifest.json"],
            "content_hash": params.get("content_hash"),
        }

    register_write_tool(registry, handler=fake_write_handler)
    expected: dict[str, str] = {}

    def approval_verifier(
        approval_id: str,
        tool_name: str,
        params: dict[str, Any],
    ) -> bool:
        return (
            tool_name == "save-itinerary"
            and approval_id == expected.get("approval_id")
            and str(params.get("revision")) == expected.get("revision")
        )

    from travel_agent.services.audit import AuditLogger
    from travel_agent.services.idempotency import SqliteIdempotencyStore

    gateway = ToolGateway(
        registry,
        idempotency_store=SqliteIdempotencyStore(work_dir / "idempotency.sqlite"),
        audit_logger=AuditLogger(work_dir / "audit.jsonl"),
        approval_verifier=approval_verifier,
        max_retries=0,
    )
    return TaskToolkit(
        tools=tools,
        registry=registry,
        gateway=gateway,
        expected_approval=expected,
        write_calls=write_calls,
    )


# ----------------------------------------------------------------------
# Evaluation-specific deterministic planner/validator wrappers
# ----------------------------------------------------------------------
class EvaluationPlanner(PlannerAgent):
    """Planner adapter that requests targeted hotel re-query after rejection."""

    def prepare_repair(
        self,
        request: TravelRequest,
        task: ResearchTask | None,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        next_revision: int,
    ) -> AgentResult:
        result = super().prepare_repair(
            request,
            task,
            validation,
            approval,
            evidence,
            candidates,
            next_revision=next_revision,
        )
        rejection = (
            approval is not None
            and approval.status is ApprovalStatus.REJECTED
            and bool(approval.feedback)
        )
        if not rejection or approval is None or result.research_task is None:
            return result
        feedback = approval.feedback or ""
        capabilities = list(result.research_task.required_capabilities)
        changed = False
        if any(keyword in feedback for keyword in ("酒店", "住宿", "经济", "预算")):
            if Capability.HOTEL not in capabilities:
                capabilities.append(Capability.HOTEL)
                changed = True
        if not changed:
            return result
        repair_task = result.research_task.model_copy(
            update={"required_capabilities": capabilities}
        )
        return result.model_copy(
            update={"research_task": repair_task, "next_node": "research"}
        )


def _normalize_budget_layer(report: ValidationReport) -> ValidationReport:
    issues: list[ValidationIssue] = []
    for issue in report.hard_errors:
        if issue.code == "budget_overrun" and issue.layer is not ErrorLayer.RESULT:
            issues.append(issue.model_copy(update={"layer": ErrorLayer.RESULT}))
        else:
            issues.append(issue)
    if issues == report.hard_errors:
        return report
    return report.model_copy(update={"hard_errors": issues})


def _capability_for_issue(
    issue: ValidationIssue,
    itinerary: Itinerary,
    candidates: Sequence[Candidate],
) -> Capability | None:
    if issue.code == "missing_transport_evidence":
        return Capability.TRAIN
    if issue.code == "opening_hours_conflict":
        for day in itinerary.days:
            for item in day.items:
                if item.item_id == issue.item_id:
                    mapping = {
                        ItineraryItemType.ATTRACTION: Capability.POI,
                        ItineraryItemType.TRANSPORT: Capability.TRAIN,
                        ItineraryItemType.HOTEL: Capability.HOTEL,
                        ItineraryItemType.TICKET: Capability.TICKET,
                    }
                    return mapping.get(item.kind)
        return Capability.POI
    if issue.code == "budget_overrun":
        has_hotel = any(
            item.kind is ItineraryItemType.HOTEL
            for day in itinerary.days
            for item in day.items
        ) or any(
            candidate.category is CandidateType.HOTEL for candidate in candidates
        )
        return Capability.HOTEL if has_hotel else Capability.POI
    return None


def _dedupe_issues(issues: Sequence[ValidationIssue]) -> list[ValidationIssue]:
    seen: set[tuple[str, str]] = set()
    result: list[ValidationIssue] = []
    for issue in issues:
        key = (issue.code, issue.item_id or "")
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


class EvaluationValidator(ValidatorAgent):
    """Validator adapter adding benchmark deterministic evidence gates.

    It reuses the core ValidatorAgent deterministic checks and adds:
    - missing inter-city transport evidence as a repairable gap;
    - partial opening-hours/budget issues as capability gaps so the graph
      repair back-edge can re-query only the affected capability;
    - DESIGN-aligned error-layer classification for budget overruns.
    """

    def __init__(self) -> None:
        super().__init__()
        self.observed_layers: list[ErrorLayer] = []

    def review(
        self,
        itinerary: Itinerary,
        evidence: list[Evidence],
        candidates: list[Candidate],
        request: TravelRequest,
        *,
        now: datetime | None = None,
    ) -> AgentResult:
        base = super().review(itinerary, evidence, candidates, request, now=now)
        report = base.validation
        if report is None:
            return base
        normalized = _normalize_budget_layer(report)
        hard_errors = list(normalized.hard_errors)

        constraints = request.constraints
        needs_transport = bool(
            constraints.origin
            and constraints.destinations
            and constraints.origin not in constraints.destinations
        )
        has_transport_evidence = any(
            item.capability is Capability.TRAIN for item in evidence
        ) or any(
            candidate.category is CandidateType.INTERCITY_TRANSPORT
            for candidate in candidates
        )
        if needs_transport and not has_transport_evidence:
            if not any(issue.code == "missing_transport_evidence" for issue in hard_errors):
                hard_errors.append(
                    ValidationIssue(
                        code="missing_transport_evidence",
                        message="缺少城际交通证据，无法完成可靠排程",
                        layer=ErrorLayer.RESULT,
                        suggested_fix="重新查询城际交通并保留来源证据",
                    )
                )

        gaps = list(normalized.evidence_gaps)
        gap_keys = {
            (gap.code, gap.item_id or "", gap.capability) for gap in gaps
        }
        for issue in hard_errors:
            capability = _capability_for_issue(issue, itinerary, candidates)
            if capability is None:
                continue
            key = (issue.code, issue.item_id or "", capability)
            if key in gap_keys:
                continue
            gap_keys.add(key)
            gaps.append(
                EvidenceGap(
                    code=issue.code,
                    item_id=issue.item_id,
                    capability=capability,
                    description=issue.message,
                    suggested_action=issue.suggested_fix,
                )
            )

        actions = list(normalized.suggested_actions)
        for issue in [*hard_errors, *normalized.warnings]:
            if issue.suggested_fix and issue.suggested_fix not in actions:
                actions.append(issue.suggested_fix)
        for gap in gaps:
            if gap.suggested_action and gap.suggested_action not in actions:
                actions.append(gap.suggested_action)

        deduped_errors = _dedupe_issues(hard_errors)
        if deduped_errors:
            blocked = normalized.status is ValidationStatus.BLOCKED or any(
                issue.code == "empty_itinerary" for issue in deduped_errors
            )
            status = ValidationStatus.BLOCKED if blocked else ValidationStatus.NEEDS_REPAIR
        else:
            status = normalized.status
        updated = normalized.model_copy(
            update={
                "status": status,
                "hard_errors": deduped_errors,
                "evidence_gaps": gaps,
                "suggested_actions": actions,
            }
        )
        self.observed_layers.extend(issue.layer for issue in deduped_errors)

        errors = [
            _agent_error(issue)
            for issue in deduped_errors
        ]
        if status is ValidationStatus.PASS:
            agent_status = AgentStatus.SUCCESS
            next_node: str | None = "request_approval"
        elif status is ValidationStatus.BLOCKED:
            agent_status = AgentStatus.BLOCKED
            next_node = None
        else:
            agent_status = AgentStatus.PARTIAL
            next_node = "repair"
        return base.model_copy(
            update={
                "status": agent_status,
                "validation": updated,
                "errors": errors,
                "next_node": next_node,
            }
        )


def _agent_error(issue: ValidationIssue) -> AgentError:
    return AgentError(
        layer=issue.layer,
        code=issue.code,
        message=issue.message,
        item_id=issue.item_id,
    )


def _tool_error_layers(toolkit: TaskToolkit) -> list[ErrorLayer]:
    layers: list[ErrorLayer] = []
    for record in toolkit.gateway.metrics.records:
        if record.error_layer is not None:
            layers.append(record.error_layer)
    return layers


def _duplicate_tool_calls(toolkit: TaskToolkit) -> int:
    """Count replayed duplicate executions; single-process runs do not replay."""

    duplicates = 0
    seen: set[tuple[str, str]] = set()
    for record in toolkit.gateway.metrics.records:
        if not record.success:
            continue
        key = (record.name, str(record.metadata.get("params_hash", "")))
        if record.metadata.get("checkpoint_replay") is True and key in seen:
            duplicates += 1
        seen.add(key)
    return duplicates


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
# Multi-agent graph execution
# ----------------------------------------------------------------------
def _run_multi_agent(
    task: EvalTask,
    request: TravelRequest,
    parsed: ParsedTaskRequest,
    work_dir: Path,
) -> tuple[RunObservation, TaskToolkit]:
    toolkit = build_task_toolkit(task, request, work_dir)
    planner = EvaluationPlanner()
    validator = EvaluationValidator()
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
    observed_layers = [
        *_tool_error_layers(toolkit),
        *validator.observed_layers,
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
        self.planner = EvaluationPlanner()

    def run(
        self,
        task: EvalTask,
        request: TravelRequest,
        parsed: ParsedTaskRequest,
        toolkit: TaskToolkit,
        work_dir: Path,
    ) -> RunObservation:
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

        self_check = _normalize_budget_layer(
            validate_itinerary(
                itinerary,
                evidence=evidence,
                candidates=candidates,
                request=request,
            )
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
            observation.itinerary is not None
            and observation.itinerary.budget.within_budget is True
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
        blocked = observation.final_status is WorkflowStatus.BLOCKED
        validation_not_pass = (
            observation.validation is not None
            and observation.validation.status is not ValidationStatus.PASS
        )
        if (
            blocked
            and observation.save_calls == 0
            and observation.repair_count <= 1
            and validation_not_pass
        ):
            return True, None
        reason = observation.failure_detail or "不可行约束未在修复上限后输出阻塞项"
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
        if mode == "multi_agent":
            observation, _toolkit = _run_multi_agent(task, request, parsed, work_dir)
        else:
            observation, _toolkit = _run_single_agent(task, request, parsed, work_dir)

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
    "EvaluationPlanner",
    "EvaluationValidator",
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
