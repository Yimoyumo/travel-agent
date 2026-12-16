"""Tests for deterministic planner cost flags and weather reminders."""

from __future__ import annotations

from datetime import date

from travel_agent.agents import PlannerAgent
from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
)
from travel_agent.domain.models import (
    BudgetRange,
    Candidate,
    Constraints,
    DateRange,
    Evidence,
    TravelRequest,
    utc_now,
)
from travel_agent.domain.protocols import ResearchTask


def _request() -> TravelRequest:
    return TravelRequest(
        request_id="req-p0-cost-weather",
        raw_input="12月20日从上海去杭州玩3天，2个人，预算500",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 22),
            ),
            travelers=2,
            trip_days=3,
            budget_range=BudgetRange(min_amount=100, max_amount=500),
        ),
    )


def _task() -> ResearchTask:
    return ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        ),
        origin="上海",
        travelers=2,
    )


def _evidence(
    evidence_id: str,
    capability: Capability,
    data: dict[str, object] | None = None,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        provider="amap" if capability is Capability.WEATHER else "test-provider",
        capability=capability,
        fetched_at=utc_now(),
        ttl=3600,
        status=EvidenceStatus.LIVE,
        data=data or {},
    )


def _candidate(
    evidence_id: str,
    *,
    external_id: str,
    category: CandidateType,
    name: str,
    price: float | None,
    provider: str = "test-provider",
) -> Candidate:
    return Candidate(
        provider=provider,
        external_id=external_id,
        category=category,
        name=name,
        city="杭州",
        price=price,
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=[evidence_id],
    )


def test_planner_distinguishes_unknown_and_free_costs_and_flags_weather() -> None:
    evidence = [
        _evidence("ev-train", Capability.TRAIN, {"price": 50}),
        _evidence("ev-hotel", Capability.HOTEL),
        _evidence("ev-free", Capability.POI, {"name": "免费博物馆"}),
        _evidence("ev-unknown", Capability.POI, {"name": "待确认展馆"}),
        *[
            _evidence(
                f"ev-weather-{day}",
                Capability.WEATHER,
                {"date": f"2026-12-{day}", "dayweather": "晴"},
            )
            for day in (16, 17, 18, 19)
        ],
    ]
    candidates = [
        _candidate(
            "ev-train",
            external_id="g1",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="G1 上海→杭州",
            price=50.0,
            provider="12306",
        ),
        _candidate(
            "ev-hotel",
            external_id="h1",
            category=CandidateType.HOTEL,
            name="待确认酒店",
            price=None,
            provider="fliggy",
        ),
        _candidate(
            "ev-free",
            external_id="free-museum",
            category=CandidateType.ATTRACTION,
            name="免费博物馆",
            price=0.0,
            provider="amap",
        ),
        _candidate(
            "ev-unknown",
            external_id="unknown-venue",
            category=CandidateType.ATTRACTION,
            name="待确认展馆",
            price=None,
            provider="amap",
        ),
    ]

    result = PlannerAgent().generate_itinerary(
        _request(),
        _task(),
        evidence,
        candidates,
    )
    itinerary = result.itinerary

    assert itinerary is not None
    items = [item for day in itinerary.days for item in day.items]
    by_title = {item.title: item for item in items}
    assert by_title["免费博物馆"].cost == 0.0
    assert by_title["免费博物馆"].cost_known is True
    assert by_title["待确认展馆"].cost == 0.0
    assert by_title["待确认展馆"].cost_known is False
    assert by_title["待确认酒店"].cost == 0.0
    assert by_title["待确认酒店"].cost_known is False
    assert by_title["G1 上海→杭州"].cost == 50.0
    assert by_title["G1 上海→杭州"].cost_known is True

    budget = itinerary.budget
    assert budget.total == 100.0
    assert budget.per_person == 50.0
    assert budget.within_budget is True
    assert budget.unconfirmed_count >= 2
    assert "待确认酒店" in budget.unconfirmed_labels
    assert "待确认展馆" in budget.unconfirmed_labels
    assert len(budget.unconfirmed_labels) == len(set(budget.unconfirmed_labels))
    free_lines = [
        line
        for line in budget.lines
        if line.label == "免费博物馆" and line.cost_known
    ]
    assert free_lines and all(line.amount == 0.0 for line in free_lines)
    unknown_lines = [line for line in budget.lines if not line.cost_known]
    assert unknown_lines

    cost_risks = [risk for risk in itinerary.risks if "费用待确认" in risk]
    assert len(cost_risks) == 1
    assert f"以下 {budget.unconfirmed_count} 项费用待确认" in cost_risks[0]
    assert "当前预算仅统计已知费用与已知免费项目" in cost_risks[0]
    assert "已确认" not in cost_risks[0]
    weather_risks = [
        risk for risk in itinerary.risks if "出行日期内暂无天气预报" in risk
    ]
    assert len(weather_risks) == 1
    assert "当前仅有 2026-12-16 ~ 2026-12-19" in weather_risks[0]
    assert "请出行前再次确认" in weather_risks[0]
    assert any("费用待确认" in item for item in itinerary.pending_confirmations)
    assert any(
        "出行日期内暂无天气预报" in item
        for item in itinerary.pending_confirmations
    )


def test_planner_does_not_warn_when_costs_known_and_weather_covers_trip() -> None:
    evidence = [
        _evidence("ev-train", Capability.TRAIN, {"price": 50}),
        _evidence("ev-hotel", Capability.HOTEL, {"price": 300}),
        _evidence("ev-free", Capability.POI, {"name": "免费博物馆"}),
        _evidence("ev-weather", Capability.WEATHER, {"date": "2026-12-20"}),
    ]
    candidates = [
        _candidate(
            "ev-train",
            external_id="g1",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="G1 上海→杭州",
            price=50.0,
            provider="12306",
        ),
        _candidate(
            "ev-hotel",
            external_id="h1",
            category=CandidateType.HOTEL,
            name="西湖酒店",
            price=300.0,
            provider="fliggy",
        ),
        _candidate(
            "ev-free",
            external_id="free-museum",
            category=CandidateType.ATTRACTION,
            name="免费博物馆",
            price=0.0,
            provider="amap",
        ),
    ]

    result = PlannerAgent().generate_itinerary(
        _request(),
        _task(),
        evidence,
        candidates,
    )
    itinerary = result.itinerary

    assert itinerary is not None
    assert itinerary.budget.unconfirmed_count == 0
    assert itinerary.budget.unconfirmed_labels == []
    assert itinerary.budget.total == 700.0
    assert itinerary.risks == []
    assert itinerary.pending_confirmations == []
