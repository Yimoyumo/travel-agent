"""Coverage tests for optional clarification fields, defaults and graph routing."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from graph_support import (
    approval_verifier_for,
    extract_interrupt,
    make_builder,
    make_fake_tools,
    make_gateway,
    register_tools,
)
from langgraph.types import Command
from pydantic import ValidationError

from travel_agent.agents.planner import PlannerAgent
from travel_agent.agents.research import ResearchAgent
from travel_agent.domain import (
    AgentStatus,
    BudgetRange,
    Capability,
    ClarificationAnswer,
    Constraints,
    DateRange,
    IntercityTransportPreference,
    LocalTransportPreference,
    Pace,
    ResearchTask,
    TravelRequest,
    WorkflowStatus,
    create_initial_state,
)
from travel_agent.evaluation import runner
from travel_agent.graph import make_thread_config
from travel_agent.tools import (
    FakeTool,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def _required_request(
    *,
    start: date = date(2026, 12, 20),
    end: date = date(2026, 12, 24),
    raw_input: str = "从上海去杭州玩5天，2个人",
) -> TravelRequest:
    return TravelRequest(
        request_id="req-clarify-coverage",
        raw_input=raw_input,
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=DateRange(start_date=start, end_date=end),
            travelers=2,
        ),
    )


def test_date_range_days_is_inclusive_and_trip_days_must_match() -> None:
    date_range = DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 24))
    assert date_range.nights == 4
    assert date_range.days == 5

    constraints = Constraints(
        origin="上海",
        destinations=["杭州"],
        date_range=date_range,
        travelers=2,
        trip_days=5,
    )
    assert constraints.trip_days == 5

    with pytest.raises(ValidationError):
        Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=date_range,
            travelers=2,
            trip_days=4,
        )


def test_clarify_skips_optional_fields_when_required_complete() -> None:
    planner = PlannerAgent()
    result = planner.clarify(_required_request())

    assert result.status is AgentStatus.SUCCESS
    assert result.clarification_questions == []


def test_clarify_only_asks_missing_required_fields() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-no-dates",
        raw_input="从上海去杭州，2个人",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            travelers=2,
        ),
    )
    result = planner.clarify(request)

    fields = {question.field for question in result.clarification_questions}
    assert result.status is AgentStatus.NEEDS_INPUT
    assert fields == {"date_range", "trip_days"}


def test_apply_clarification_answers_derives_date_range_from_departure() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-single-departure",
        raw_input="去杭州玩4天，3个人",
        constraints=Constraints(
            destinations=["杭州"],
            travelers=3,
            trip_days=4,
        ),
    )
    questions = planner.clarify(request).clarification_questions
    assert {question.field for question in questions} == {"origin", "date_range"}

    updated = planner.apply_clarification_answers(
        request,
        {"origin": "上海", "date_range": "2026-12-20"},
        questions,
    )

    assert updated.constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 23),
    )
    assert updated.constraints.trip_days == 4
    assert planner.clarify(updated).status is AgentStatus.SUCCESS


def test_clarify_prompts_are_contextual_for_missing_required_fields() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-contextual-clarify",
        raw_input="寒假带孩子去厦门玩4天，3个人",
        constraints=Constraints(
            destinations=["厦门"],
            travelers=3,
            trip_days=4,
        ),
    )
    result = planner.clarify(request)

    questions = {question.field: question.prompt for question in result.clarification_questions}
    assert set(questions) == {"origin", "date_range"}
    assert "厦门" in questions["origin"]
    assert "出发" in questions["origin"]
    assert "4天" in questions["date_range"]


def test_complete_single_departure_input_skips_clarification() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-complete-single-date",
        raw_input="2026年12月20日从上海去杭州玩5天，2个人",
    )

    enriched = planner.enrich_request(request)
    assert enriched.constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 24),
    )
    assert enriched.constraints.is_complete

    result = planner.clarify(enriched)
    assert result.status is AgentStatus.SUCCESS
    assert result.clarification_questions == []


def test_apply_default_assumptions_fills_unmentioned_optional_fields() -> None:
    planner = PlannerAgent()
    updated = planner.apply_default_assumptions(_required_request())

    constraints = updated.constraints
    assert constraints.budget_range == BudgetRange(
        currency="CNY",
        min_amount=0,
        max_amount=5000,
    )
    assert constraints.intercity_transport is IntercityTransportPreference.FLEXIBLE
    assert constraints.local_transport is LocalTransportPreference.FLEXIBLE
    assert constraints.trip_days == 5
    assert constraints.pace is Pace.BALANCED
    assert constraints.interests == ["景点"]
    assert updated.default_assumptions
    assert planner.apply_default_assumptions(updated) == updated


def test_apply_clarification_answers_parses_new_fields() -> None:
    planner = PlannerAgent()
    request = _required_request(
        start=date(2026, 12, 20),
        end=date(2026, 12, 22),
    )
    questions = planner.clarify(request).clarification_questions
    updated = planner.apply_clarification_answers(
        request,
        {
            "budget_range": "3000-5000",
            "intercity_transport": "高铁",
            "local_transport": "地铁",
            "trip_days": "三天",
            "pace": "轻松",
            "interests": "美食、博物馆和自然风光",
        },
        questions,
    )
    constraints = updated.constraints
    assert constraints.budget_range == BudgetRange(min_amount=3000, max_amount=5000)
    assert constraints.intercity_transport is IntercityTransportPreference.TRAIN
    assert constraints.local_transport is LocalTransportPreference.PUBLIC_TRANSIT
    assert constraints.trip_days == 3
    assert constraints.pace is Pace.RELAXED
    assert constraints.interests == ["美食", "博物馆", "自然风光"]
    answered = {answer.field: answer.answer for answer in updated.clarification_answers}
    assert answered["intercity_transport"] == "train"
    assert answered["local_transport"] == "public_transit"
    assert answered["pace"] == "relaxed"
    assert answered["trip_days"] == "3"
    assert planner.clarify(updated).status is AgentStatus.SUCCESS


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("火车", IntercityTransportPreference.TRAIN),
        ("飞机", IntercityTransportPreference.FLIGHT),
        ("自驾", IntercityTransportPreference.CAR),
        ("大巴", IntercityTransportPreference.BUS),
        ("都可以", IntercityTransportPreference.FLEXIBLE),
    ],
)
def test_apply_intercity_transport_chinese_mapping(
    raw: str,
    expected: IntercityTransportPreference,
) -> None:
    planner = PlannerAgent()
    request = _required_request()
    updated = planner.apply_clarification_answers(
        request,
        {"intercity_transport": raw},
    )
    assert updated.constraints.intercity_transport is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("公共交通", LocalTransportPreference.PUBLIC_TRANSIT),
        ("步行", LocalTransportPreference.WALKING),
        ("骑行", LocalTransportPreference.CYCLING),
        ("打车", LocalTransportPreference.DRIVING),
        ("不确定", LocalTransportPreference.FLEXIBLE),
    ],
)
def test_apply_local_transport_chinese_mapping(
    raw: str,
    expected: LocalTransportPreference,
) -> None:
    planner = PlannerAgent()
    request = _required_request()
    updated = planner.apply_clarification_answers(
        request,
        {"local_transport": raw},
    )
    assert updated.constraints.local_transport is expected


def test_skip_answers_apply_defaults_and_are_not_asked_again() -> None:
    planner = PlannerAgent()
    request = _required_request(
        start=date(2026, 12, 20),
        end=date(2026, 12, 24),
    )
    questions = planner.clarify(request).clarification_questions
    updated = planner.apply_clarification_answers(
        request,
        {
            "budget_range": "跳过",
            "intercity_transport": "都可以",
            "local_transport": "不确定",
            "trip_days": "跳过",
            "pace": "跳过",
            "interests": "跳过",
        },
        questions,
    )
    constraints = updated.constraints
    assert constraints.budget_range == BudgetRange(
        currency="CNY",
        min_amount=0,
        max_amount=5000,
    )
    assert constraints.intercity_transport is IntercityTransportPreference.FLEXIBLE
    assert constraints.local_transport is LocalTransportPreference.FLEXIBLE
    assert constraints.trip_days == 5
    assert constraints.pace is Pace.BALANCED
    assert constraints.interests == ["景点"]
    answered_fields = {answer.field for answer in updated.clarification_answers}
    assert {
        "budget_range",
        "intercity_transport",
        "local_transport",
        "trip_days",
        "pace",
        "interests",
    } <= answered_fields
    assert any("默认" in assumption for assumption in updated.default_assumptions)
    assert planner.clarify(updated).status is AgentStatus.SUCCESS


def test_after_clarify_enters_interrupt_when_runtime_requests_it(
    tmp_path: Path,
) -> None:
    tools = make_fake_tools()
    gateway = make_gateway(
        register_tools(tools),
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    request = TravelRequest(
        request_id="req-required-clarify",
        raw_input="从上海去杭州，2个人",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            travelers=2,
        ),
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-optional-clarify")
        paused = graph.invoke(create_initial_state(request), config)

        clarification = extract_interrupt(paused)
        assert clarification["type"] == "clarification"
        assert {question["field"] for question in clarification["questions"]} == {
            "date_range",
            "trip_days",
        }
        paused_state = graph.get_state(config)
        assert list(paused_state.next) == ["ask_clarification"]
        assert paused_state.values["runtime"].next_node == "ask_clarification"
        assert paused_state.values["runtime"].status is WorkflowStatus.CLARIFYING

        answer_values = {"date_range": "2026-12-20", "trip_days": "5"}
        answer_payload = {
            question["question_id"]: answer_values[question["field"]]
            for question in clarification["questions"]
        }
        approval_pause = graph.invoke(Command(resume=answer_payload), config)
        approval = extract_interrupt(approval_pause)
        assert approval["type"] == "approval"
        approval_state = graph.get_state(config).values
        defaults = approval_state["request"].constraints
        assert defaults.date_range == DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 24),
        )
        assert defaults.trip_days == 5
        assert defaults.budget_range == BudgetRange(
            currency="CNY",
            min_amount=0,
            max_amount=5000,
        )
        assert defaults.interests == ["景点"]
        assert approval_state["request"].default_assumptions
        final = graph.invoke(Command(resume={"decision": "cancel"}), config)
        assert final["runtime"].status is WorkflowStatus.CANCELLED


def test_plan_research_and_route_use_transport_preferences() -> None:
    planner = PlannerAgent()
    task = planner.plan_research(
        _required_request().model_copy(
            update={
                "constraints": _required_request().constraints.model_copy(
                    update={
                        "budget_range": BudgetRange(min_amount=0, max_amount=5000),
                        "intercity_transport": IntercityTransportPreference.FLIGHT,
                        "local_transport": LocalTransportPreference.CYCLING,
                        "interests": ["美食"],
                        "pace": Pace.RELAXED,
                    }
                )
            }
        )
    ).research_task
    assert task is not None
    assert task.intercity_transport is IntercityTransportPreference.FLIGHT
    assert task.local_transport is LocalTransportPreference.CYCLING


@pytest.mark.parametrize(
    ("preference", "expected_mode"),
    [
        (LocalTransportPreference.PUBLIC_TRANSIT, "bus"),
        (LocalTransportPreference.WALKING, "walk"),
        (LocalTransportPreference.CYCLING, "bike"),
        (LocalTransportPreference.DRIVING, "driving"),
    ],
)
async def test_research_route_selects_mode_from_local_transport(
    preference: LocalTransportPreference,
    expected_mode: str,
) -> None:
    route_calls: list[dict[str, Any]] = []

    def poi_response(params: dict[str, Any], context: ToolContext) -> Any:
        del params, context
        return [
            {"id": "poi-1", "name": "西湖", "lng": 120.15, "lat": 30.28},
            {"id": "poi-2", "name": "灵隐寺", "lng": 120.13, "lat": 30.24},
        ]

    def route_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        route_calls.append(dict(params))
        return []

    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=poi_response,
        max_retries=0,
    )
    route_point = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "lng": {"type": "number"},
            "lat": {"type": "number"},
        },
    }
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": route_point,
            "destination": route_point,
            "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
        },
        required=["origin", "destination", "mode"],
        default_response=route_response,
        max_retries=0,
    )
    tools: list[FakeTool] = [poi_tool, route_tool]
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    gateway = ToolGateway(registry, max_retries=0)
    task = ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        ),
        origin="上海",
        travelers=2,
        local_transport=preference,
        required_capabilities=[Capability.POI, Capability.ROUTE],
    )
    await ResearchAgent(gateway).run(task)
    assert route_calls
    assert route_calls[0]["mode"] == expected_mode


@pytest.mark.parametrize(
    "preference",
    [
        IntercityTransportPreference.FLIGHT,
        IntercityTransportPreference.CAR,
        IntercityTransportPreference.BUS,
    ],
)
async def test_research_warns_when_non_rail_intercity_preference_is_used(
    preference: IntercityTransportPreference,
) -> None:
    gateway = ToolGateway(ToolRegistry(), max_retries=0)
    task = ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        ),
        origin="上海",
        travelers=2,
        intercity_transport=preference,
        required_capabilities=[],
    )
    result = await ResearchAgent(gateway).run(task)

    assert (
        "当前城际实时工具仅覆盖 12306 铁路，已按铁路查询，其他交通偏好需人工确认" in result.warnings
    )
    assert task.intercity_transport is preference


@pytest.mark.parametrize(
    "preference",
    [
        IntercityTransportPreference.TRAIN,
        IntercityTransportPreference.FLEXIBLE,
    ],
)
async def test_research_does_not_warn_for_rail_or_flexible_preference(
    preference: IntercityTransportPreference,
) -> None:
    gateway = ToolGateway(ToolRegistry(), max_retries=0)
    task = ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        ),
        origin="上海",
        travelers=2,
        intercity_transport=preference,
        required_capabilities=[],
    )
    result = await ResearchAgent(gateway).run(task)

    assert not any("12306" in warning or "城际实时工具" in warning for warning in result.warnings)


def test_evaluation_parser_fills_new_defaults_and_skips_clarification() -> None:
    planner = PlannerAgent()
    for task in runner.load_tasks():
        parsed = runner.parse_task_request(task)
        request = parsed.request
        if request is None:
            continue
        constraints = request.constraints
        assert constraints.trip_days is not None
        assert constraints.intercity_transport is not None
        assert constraints.local_transport is not None
        assert constraints.pace is not None
        assert constraints.budget_range is not None
        assert constraints.interests
        assert constraints.date_range is not None
        assert constraints.trip_days == constraints.date_range.days
        result = planner.clarify(request)
        assert result.status is AgentStatus.SUCCESS, task.id


def test_apply_clarification_answers_reconciles_trip_days_with_date_range() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-days-range-conflict",
        raw_input="寒假带孩子去厦门玩4天，3个人，预算8000元",
        constraints=Constraints(
            destinations=["厦门"],
            travelers=3,
            trip_days=4,
            budget_range=BudgetRange(min_amount=8000, max_amount=8000),
        ),
    )
    questions = planner.clarify(request).clarification_questions
    assert {"origin", "date_range"} <= {question.field for question in questions}

    updated = planner.apply_clarification_answers(
        request,
        {"origin": "上海", "date_range": "2026-12-20..2026-12-24"},
        questions,
    )

    constraints = updated.constraints
    assert constraints.origin == "上海"
    assert constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 24),
    )
    assert constraints.trip_days == 5
    assert any("已按日期范围 5 天规划" in item for item in updated.default_assumptions)
    remaining = {question.field for question in planner.clarify(updated).clarification_questions}
    assert "origin" not in remaining
    assert "date_range" not in remaining


def test_apply_clarification_answers_keeps_applicable_fields_on_conflict() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-partial-answers",
        raw_input="去杭州玩4天",
        constraints=Constraints(destinations=["杭州"], trip_days=4),
    )
    questions = planner.clarify(request).clarification_questions

    updated = planner.apply_clarification_answers(
        request,
        {"origin": "上海", "date_range": "不是日期"},
        questions,
    )

    assert updated.constraints.origin == "上海"
    assert updated.constraints.date_range is None
    assert {question.field for question in planner.clarify(updated).clarification_questions} >= {
        "date_range"
    }


def test_apply_clarification_answers_is_idempotent() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-idempotent-answers",
        raw_input="去杭州玩2天，2个人",
        constraints=Constraints(destinations=["杭州"], travelers=2),
    )
    questions = planner.clarify(request).clarification_questions
    payload = {"origin": "上海", "date_range": "2026-12-20..2026-12-21"}

    first = planner.apply_clarification_answers(request, payload, questions)
    second = planner.apply_clarification_answers(first, payload, questions)

    assert second.constraints == first.constraints
    assert len(second.clarification_answers) == len(first.clarification_answers)
    assert second.default_assumptions == first.default_assumptions


def test_clarify_does_not_repeat_stored_answers() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-stored-answers",
        raw_input="去杭州玩2天，2个人",
        constraints=Constraints(destinations=["杭州"], travelers=2),
        clarification_answers=[
            ClarificationAnswer(question_id="q-origin", field="origin", answer="上海"),
            ClarificationAnswer(
                question_id="q-date_range",
                field="date_range",
                answer="2026-12-20..2026-12-21",
            ),
        ],
    )

    result = planner.clarify(request)

    fields = {question.field for question in result.clarification_questions}
    assert "origin" not in fields
    assert "date_range" not in fields


def test_graph_persists_reapplied_stored_answers(tmp_path: Path) -> None:
    tools = make_fake_tools()
    gateway = make_gateway(
        register_tools(tools),
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    request = TravelRequest(
        request_id="req-graph-stored-answers",
        raw_input="去杭州玩2天，2个人",
        constraints=Constraints(destinations=["杭州"], travelers=2),
        clarification_answers=[
            ClarificationAnswer(question_id="q-origin", field="origin", answer="上海"),
            ClarificationAnswer(
                question_id="q-date_range",
                field="date_range",
                answer="2026-12-20..2026-12-21",
            ),
        ],
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-stored-answers")
        paused = graph.invoke(create_initial_state(request), config)
        paused_state = graph.get_state(config)
        values = paused_state.values["request"]

        assert values.constraints.origin == "上海"
        assert values.constraints.date_range == DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
        )
        approval = extract_interrupt(paused)
        assert approval["type"] == "approval"
        assert values.constraints.budget_range is not None
        assert values.constraints.trip_days == 2
        assert values.default_assumptions
