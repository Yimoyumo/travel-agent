"""Planner research planning and repair-target tests."""

from __future__ import annotations

from datetime import date

from graph_support import make_complete_request

from travel_agent.agents import PlannerAgent
from travel_agent.domain import (
    ApprovalState,
    ApprovalStatus,
    Capability,
    DateRange,
)


def test_planner_plan_research_includes_conditional_route_and_ticket() -> None:
    planner = PlannerAgent()
    complete = planner.plan_research(make_complete_request())
    assert complete.research_task is not None
    complete_capabilities = {
        Capability.TRAIN,
        Capability.POI,
        Capability.WEATHER,
        Capability.HOTEL,
        Capability.WEB,
        Capability.TICKET,
        Capability.GEOCODE,
    }
    assert set(complete.research_task.required_capabilities) == complete_capabilities
    assert len(complete.research_task.required_capabilities) == len(complete_capabilities)
    assert complete.research_task.tool_budget == max(
        30,
        len(complete.research_task.destinations) * 12 + 10,
    )
    freshness = {
        item.capability: item.max_age_seconds
        for item in complete.research_task.freshness_requirements
    }
    assert freshness[Capability.GEOCODE] == 86400
    assert freshness[Capability.TICKET] == 600
    assert Capability.POI_DETAIL not in freshness
    assert Capability.ROUTE not in freshness
    assert Capability.NEARBY not in freshness
    assert Capability.DISTANCE not in freshness
    assert Capability.NAV_LINK not in freshness
    assert Capability.TAXI_LINK not in freshness
    assert Capability.PERSONAL_MAP not in freshness
    assert Capability.REVERSE_GEOCODE not in freshness
    assert set(freshness) == complete_capabilities

    base_request = make_complete_request()
    same_city_day_trip = base_request.model_copy(
        update={
            "constraints": base_request.constraints.model_copy(
                update={
                    "origin": "杭州",
                    "destinations": ["杭州"],
                    "date_range": DateRange(
                        start_date=date(2026, 12, 20),
                        end_date=date(2026, 12, 20),
                    ),
                    "interests": [],
                }
            )
        }
    )
    day_result = planner.plan_research(same_city_day_trip)
    assert day_result.research_task is not None
    assert set(day_result.research_task.required_capabilities) == {
        Capability.POI,
        Capability.WEB,
        Capability.WEATHER,
        Capability.GEOCODE,
        Capability.TICKET,
    }


def test_planner_plan_research_scales_budget_and_keeps_capabilities_unique() -> None:
    planner = PlannerAgent()
    request = make_complete_request()
    two_city_request = request.model_copy(
        update={
            "constraints": request.constraints.model_copy(
                update={
                    "destinations": ["杭州", "苏州"],
                    "interests": [],
                }
            )
        }
    )

    result = planner.plan_research(two_city_request)

    assert result.research_task is not None
    task = result.research_task
    assert task.tool_budget == 34
    assert len(task.required_capabilities) == len(set(task.required_capabilities))
    assert Capability.WEB in task.required_capabilities
    assert Capability.NEARBY not in task.required_capabilities
    assert Capability.POI_DETAIL not in task.required_capabilities
    assert Capability.ROUTE not in task.required_capabilities
    assert Capability.PERSONAL_MAP not in task.required_capabilities
    assert Capability.HOTEL in task.required_capabilities
    assert Capability.GEOCODE in task.required_capabilities
    assert {item.capability for item in task.freshness_requirements} == set(
        task.required_capabilities
    )


def test_planner_prepare_repair_targets_feedback_capabilities() -> None:
    planner = PlannerAgent()
    request = make_complete_request()

    cases = {
        "酒店太贵，换一家": [Capability.HOTEL],
        "景点安排太赶，换一个": [Capability.POI],
        "门票太贵，去掉付费项目": [Capability.TICKET],
        "高铁车次时间不合适": [Capability.TRAIN],
        "市内路线不合理": [Capability.ROUTE],
        "酒店预算占比太高，请换成更经济的酒店并去掉一个付费景点": [
            Capability.HOTEL,
            Capability.POI,
            Capability.TICKET,
        ],
    }
    for feedback, expected in cases.items():
        approval = ApprovalState(
            status=ApprovalStatus.REJECTED,
            feedback=feedback,
            round=1,
            max_rounds=2,
        )
        result = planner.prepare_repair(
            request,
            None,
            None,
            approval,
            [],
            [],
            next_revision=2,
        )
        assert result.research_task is not None
        assert result.research_task.required_capabilities == expected
        assert result.next_node == "research"
