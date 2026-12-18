"""Tests for deterministic planner cost flags and weather reminders."""

from __future__ import annotations

from datetime import date

from travel_agent.agents import PlannerAgent
from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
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
    data: dict[str, object] | None = None,
    source_url: str | None = None,
    summary: str = "",
) -> Candidate:
    return Candidate(
        provider=provider,
        external_id=external_id,
        category=category,
        name=name,
        city="杭州",
        summary=summary,
        price=price,
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=[evidence_id],
        source_url=source_url,
        data=data or {},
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
    assert budget.within_budget is None
    assert budget.unconfirmed_count >= 2
    assert "待确认酒店" in budget.unconfirmed_labels
    assert "待确认展馆" in budget.unconfirmed_labels
    assert len(budget.unconfirmed_labels) == len(set(budget.unconfirmed_labels))
    free_lines = [line for line in budget.lines if line.label == "免费博物馆" and line.cost_known]
    assert free_lines and all(line.amount == 0.0 for line in free_lines)
    unknown_lines = [line for line in budget.lines if not line.cost_known]
    assert unknown_lines

    cost_risks = [risk for risk in itinerary.risks if "费用待确认" in risk]
    assert len(cost_risks) == 1
    assert f"以下 {budget.unconfirmed_count} 项费用待确认" in cost_risks[0]
    assert "当前预算仅统计已知费用与已知免费项目" in cost_risks[0]
    assert "已确认" not in cost_risks[0]
    weather_risks = [risk for risk in itinerary.risks if "出行日期内暂无天气预报" in risk]
    assert len(weather_risks) == 1
    assert "当前仅有 2026-12-16 ~ 2026-12-19" in weather_risks[0]
    assert "请出行前再次确认" in weather_risks[0]
    assert any("费用待确认" in item for item in itinerary.pending_confirmations)
    assert any("出行日期内暂无天气预报" in item for item in itinerary.pending_confirmations)


def test_planner_does_not_warn_when_costs_known_and_weather_covers_trip() -> None:
    evidence = [
        _evidence("ev-train", Capability.TRAIN, {"price": 50}),
        _evidence("ev-hotel", Capability.HOTEL, {"price": 300}),
        _evidence(
            "ev-free",
            Capability.POI,
            {"name": "免费博物馆", "opening_hours": "09:00-17:00"},
        ),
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
    hotel_reminder = "酒店房型、是否含税、取消政策与最终价格待确认，请通过预订链接核实：西湖酒店"
    assert itinerary.risks == [hotel_reminder]
    assert itinerary.pending_confirmations == [hotel_reminder]
    assert not any("费用待确认" in risk for risk in itinerary.risks)
    assert not any("开放时间" in risk for risk in itinerary.risks)
    assert not any("城际交通" in risk for risk in itinerary.risks)


def test_planner_adds_aggregated_attraction_hotel_and_transport_reminders() -> None:
    evidence = [
        _evidence("ev-train-unknown", Capability.TRAIN, {}),
        _evidence("ev-hotel-ok", Capability.HOTEL, {"price": 300}),
        _evidence(
            "ev-free-museum",
            Capability.POI,
            {"name": "免费博物馆", "opening_hours": "09:00-17:00"},
        ),
        _evidence(
            "ev-missing-museum",
            Capability.POI,
            {"name": "待确认博物馆"},
        ),
        _evidence(
            "ev-hours-known",
            Capability.POI,
            {"name": "有开放时间景点", "营业时间": "08:30-17:00"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-train-unknown",
            external_id="g1",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="G1 上海→杭州",
            price=None,
            provider="12306",
        ),
        _candidate(
            "ev-hotel-ok",
            external_id="h1",
            category=CandidateType.HOTEL,
            name="西湖酒店",
            price=300.0,
            provider="fliggy",
        ),
        _candidate(
            "ev-free-museum",
            external_id="free-museum",
            category=CandidateType.ATTRACTION,
            name="免费博物馆",
            price=0.0,
            provider="amap",
        ),
        _candidate(
            "ev-missing-museum",
            external_id="missing-museum",
            category=CandidateType.ATTRACTION,
            name="待确认博物馆",
            price=30.0,
            provider="amap",
        ),
        _candidate(
            "ev-hours-known",
            external_id="hours-known",
            category=CandidateType.ATTRACTION,
            name="有开放时间景点",
            price=40.0,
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
    risks = itinerary.risks
    pending = itinerary.pending_confirmations
    assert len(risks) == len(set(risks))
    assert len(pending) == len(set(pending))
    assert len(risks) <= 6

    cost_reminders = [risk for risk in risks if "费用待确认，当前预算仅统计" in risk]
    assert len(cost_reminders) == 1
    assert "免费博物馆" not in cost_reminders[0]

    attraction_reminders = [risk for risk in risks if "开放时间/预约要求待确认" in risk]
    assert len(attraction_reminders) == 1
    assert attraction_reminders[0].startswith("以下景点开放时间/预约要求待确认，请出行前核实：")
    assert "待确认博物馆" in attraction_reminders[0]
    assert "免费博物馆" not in attraction_reminders[0]
    assert "有开放时间景点" not in attraction_reminders[0]
    assert "博物馆/纪念馆等场馆可能需要预约" in attraction_reminders[0]

    hotel_reminders = [
        risk for risk in risks if "酒店房型、是否含税、取消政策与最终价格待确认" in risk
    ]
    assert len(hotel_reminders) == 1
    assert "西湖酒店" in hotel_reminders[0]

    transport_reminders = [risk for risk in risks if "城际交通票价、余票及座席信息待确认" in risk]
    assert len(transport_reminders) == 1
    assert "G1 上海→杭州" in transport_reminders[0]
    assert "12306 或承运方为准" in transport_reminders[0]

    for reminder in [
        *attraction_reminders,
        *hotel_reminders,
        *transport_reminders,
        *cost_reminders,
    ]:
        assert reminder in pending
        assert reminder in risks
    for text_value in [*risks, *pending]:
        assert "已确认" not in text_value
        assert "已预订" not in text_value


def test_planner_attraction_reminder_lists_at_most_five_names() -> None:
    request = _request()
    task = _task()
    long_range = DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 25),
    )
    request = request.model_copy(
        update={
            "constraints": request.constraints.model_copy(
                update={"date_range": long_range, "trip_days": 6}
            )
        }
    )
    task = task.model_copy(update={"date_range": long_range})
    evidence: list[Evidence] = []
    candidates: list[Candidate] = []
    for index, name in enumerate(
        ["景点A", "景点B", "景点C", "景点D", "景点E", "景点F"],
        start=1,
    ):
        evidence_id = f"ev-attraction-{index}"
        evidence.append(_evidence(evidence_id, Capability.POI, {"name": name}))
        candidates.append(
            _candidate(
                evidence_id,
                external_id=f"attraction-{index}",
                category=CandidateType.ATTRACTION,
                name=name,
                price=float(index * 10),
                provider="amap",
            )
        )
    # Keep the hotel absent so the attraction reminder is easy to isolate.
    result = PlannerAgent().generate_itinerary(request, task, evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    attraction_reminders = [risk for risk in itinerary.risks if "开放时间/预约要求待确认" in risk]
    assert len(attraction_reminders) == 1
    reminder = attraction_reminders[0]
    for name in ["景点A", "景点B", "景点C", "景点D", "景点E"]:
        assert name in reminder
    assert "景点F" not in reminder
    assert "等 6 个" in reminder


def test_planner_reminders_handle_missing_data_without_crashing() -> None:
    empty_result = PlannerAgent().generate_itinerary(
        _request(),
        _task(),
        [],
        [],
    )
    empty_itinerary = empty_result.itinerary
    assert empty_itinerary is not None
    assert empty_itinerary.risks == []
    assert not any("酒店房型" in item for item in empty_itinerary.pending_confirmations)
    assert not any(
        "开放时间/预约要求待确认" in item for item in empty_itinerary.pending_confirmations
    )

    evidence = [_evidence("ev-empty", Capability.POI, {})]
    candidates = [
        _candidate(
            "ev-empty",
            external_id="empty-attraction",
            category=CandidateType.ATTRACTION,
            name="空白景点",
            price=None,
            provider="amap",
        )
    ]
    result = PlannerAgent().generate_itinerary(
        _request(),
        _task(),
        evidence,
        candidates,
    )
    itinerary = result.itinerary
    assert itinerary is not None
    assert any("空白景点" in risk and "开放时间/预约要求待确认" in risk for risk in itinerary.risks)


def test_planner_uses_clean_day_titles() -> None:
    result = PlannerAgent().generate_itinerary(_request(), _task(), [], [])
    itinerary = result.itinerary
    assert itinerary is not None
    assert [day.title for day in itinerary.days] == ["杭州", "杭州", "杭州"]


def test_planner_builds_real_rain_backup_from_indoor_candidate() -> None:
    evidence = [
        _evidence(
            "ev-weather-rain",
            Capability.WEATHER,
            {"date": "2026-12-20", "dayweather": "小雨", "nightweather": "中雨"},
        ),
        _evidence(
            "ev-rain-outdoor",
            Capability.POI,
            {"name": "西湖", "type": "风景名胜"},
        ),
        _evidence(
            "ev-rain-indoor",
            Capability.POI,
            {
                "name": "浙江省博物馆",
                "address": "杭州市上城区孤山路25号",
                "type": "博物馆",
            },
        ),
        _evidence(
            "ev-rain-indoor-2",
            Capability.POI,
            {
                "name": "杭州博物馆",
                "address": "杭州市上城区粮道山18号",
                "type": "博物馆",
            },
        ),
        _evidence(
            "ev-rain-indoor-3",
            Capability.POI,
            {
                "name": "中国丝绸博物馆",
                "address": "杭州市西湖区玉皇山路73-1号",
                "type": "博物馆",
            },
        ),
    ]
    candidates = [
        _candidate(
            "ev-rain-outdoor",
            external_id="rain-outdoor",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
        ),
        _candidate(
            "ev-rain-indoor",
            external_id="rain-indoor",
            category=CandidateType.ATTRACTION,
            name="浙江省博物馆",
            price=30.0,
            provider="amap",
            data={
                "address": "杭州市上城区孤山路25号",
                "type": "博物馆",
                "keyword": "博物馆",
            },
            source_url="https://example.com/poi/zhejiang-museum",
        ),
        _candidate(
            "ev-rain-indoor-2",
            external_id="rain-indoor-2",
            category=CandidateType.ATTRACTION,
            name="杭州博物馆",
            price=40.0,
            provider="amap",
            data={
                "address": "杭州市上城区粮道山18号",
                "type": "博物馆",
                "keyword": "博物馆",
            },
            source_url="https://example.com/poi/hangzhou-museum",
        ),
        _candidate(
            "ev-rain-indoor-3",
            external_id="rain-indoor-3",
            category=CandidateType.ATTRACTION,
            name="中国丝绸博物馆",
            price=50.0,
            provider="amap",
            data={
                "address": "杭州市西湖区玉皇山路73-1号",
                "type": "博物馆",
                "keyword": "博物馆",
            },
            source_url="https://example.com/poi/silk-museum",
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    rainy_day = itinerary.days[0]
    assert len(rainy_day.weather_backups) == 1
    backup = rainy_day.weather_backups[0]
    assert backup.day == 1
    assert backup.date == date(2026, 12, 20)
    assert backup.weather == "小雨/中雨"
    assert backup.backup_name == "中国丝绸博物馆"
    assert backup.address == "杭州市西湖区玉皇山路73-1号"
    assert backup.evidence_ids == ["ev-rain-indoor-3"]
    assert backup.source_url == "https://example.com/poi/silk-museum"
    assert backup.is_fallback_missing is False
    assert "请确认开放时间与预约" in backup.reason
    assert any(
        "第 1 天有雨，已提供室内备选，请确认开放时间与预约" in item
        for item in itinerary.pending_confirmations
    )
    assert not any(day.weather_backups for day in itinerary.days[1:])
    assert "已确认" not in backup.reason
    assert "已预订" not in backup.reason


def test_planner_marks_missing_rain_backup_without_inventing_place() -> None:
    evidence = [
        _evidence(
            "ev-weather-rain",
            Capability.WEATHER,
            {"date": "2026-12-20", "condition": "大雨"},
        ),
        _evidence("ev-outdoor-only", Capability.POI, {"name": "西湖"}),
    ]
    candidates = [
        _candidate(
            "ev-outdoor-only",
            external_id="outdoor-only",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
        )
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    backups = itinerary.days[0].weather_backups
    assert len(backups) == 1
    backup = backups[0]
    assert backup.is_fallback_missing is True
    assert backup.backup_name == ""
    assert backup.address is None
    assert backup.evidence_ids == []
    assert "大雨" == backup.weather
    assert "暂无合适室内备选" in backup.reason
    reminder = "第 1 天有雨，但当前证据中暂无合适室内备选，请出行前确认或调整行程。"
    assert reminder in itinerary.risks
    assert reminder in itinerary.pending_confirmations


def test_planner_does_not_create_weather_backup_when_forecast_out_of_range() -> None:
    evidence = [
        _evidence(
            "ev-weather-old",
            Capability.WEATHER,
            {"date": "2026-12-16", "dayweather": "小雨"},
        ),
        _evidence("ev-indoor", Capability.POI, {"name": "浙江省博物馆"}),
    ]
    candidates = [
        _candidate(
            "ev-indoor",
            external_id="indoor-museum",
            category=CandidateType.ATTRACTION,
            name="浙江省博物馆",
            price=0.0,
            provider="amap",
        )
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    assert not any(day.weather_backups for day in itinerary.days)
    assert any("出行日期内暂无天气预报" in risk for risk in itinerary.risks)
    assert not any("有雨" in risk for risk in itinerary.risks)


def test_planner_does_not_reuse_selected_indoor_item_as_rain_backup() -> None:
    evidence = [
        _evidence(
            "ev-weather-rain",
            Capability.WEATHER,
            {"date": "2026-12-20", "weather": "阵雨"},
        ),
        _evidence(
            "ev-museum",
            Capability.POI,
            {
                "name": "中国丝绸博物馆",
                "address": "杭州市西湖区玉皇山路73-1号",
            },
        ),
    ]
    candidates = [
        _candidate(
            "ev-museum",
            external_id="silk-museum",
            category=CandidateType.ATTRACTION,
            name="中国丝绸博物馆",
            price=0.0,
            provider="amap",
            data={"address": "杭州市西湖区玉皇山路73-1号"},
            source_url="https://example.com/poi/silk-museum",
        )
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    backup = itinerary.days[0].weather_backups[0]
    assert backup.is_fallback_missing is True
    assert backup.backup_name == ""
    assert backup.evidence_ids == []
    assert backup.address is None
    assert "暂无合适室内备选" in backup.reason


def test_planner_prefers_hotel_near_attraction_core_over_cheapest_far_hotel() -> None:
    evidence = [
        _evidence(
            "ev-attraction-core",
            Capability.POI,
            {"name": "西湖", "location": "120.150,30.250"},
        ),
        _evidence(
            "ev-hotel-near",
            Capability.HOTEL,
            {"price": 180, "location": "120.151,30.251"},
        ),
        _evidence(
            "ev-hotel-far",
            Capability.HOTEL,
            {"price": 48, "location": "120.270,30.310"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-attraction-core",
            external_id="attr-core",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
            data={"location": "120.150,30.250"},
        ),
        _candidate(
            "ev-hotel-far",
            external_id="hotel-far",
            category=CandidateType.HOTEL,
            name="远郊便宜酒店",
            price=48.0,
            provider="fliggy",
            data={"location": "120.270,30.310"},
        ),
        _candidate(
            "ev-hotel-near",
            external_id="hotel-near",
            category=CandidateType.HOTEL,
            name="湖滨酒店",
            price=180.0,
            provider="fliggy",
            data={"location": "120.151,30.251"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    hotel_items = [
        item for day in itinerary.days for item in day.items if item.kind is ItineraryItemType.HOTEL
    ]
    assert len(hotel_items) == 1
    hotel = hotel_items[0]
    assert hotel.title == "湖滨酒店"
    assert any("住宿区位说明" in note for note in hotel.notes)
    assert not any("酒店选址提示" in risk for risk in itinerary.risks)


def test_planner_warns_when_only_far_hotel_is_available() -> None:
    evidence = [
        _evidence(
            "ev-attraction-core",
            Capability.POI,
            {"name": "西湖", "location": "120.150,30.250"},
        ),
        _evidence(
            "ev-hotel-far",
            Capability.HOTEL,
            {"price": 48, "location": "120.270,30.310"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-attraction-core",
            external_id="attr-core",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
            data={"location": "120.150,30.250"},
        ),
        _candidate(
            "ev-hotel-far",
            external_id="hotel-far",
            category=CandidateType.HOTEL,
            name="远郊便宜酒店",
            price=48.0,
            provider="fliggy",
            data={"location": "120.270,30.310"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    assert any("酒店选址提示" in risk for risk in itinerary.risks)
    assert any("酒店选址提示" in item for item in itinerary.pending_confirmations)
    hotel = next(
        item for day in itinerary.days for item in day.items if item.kind is ItineraryItemType.HOTEL
    )
    assert "住宿区位说明" in " ".join(hotel.notes)


def test_planner_prioritizes_interest_matches_beyond_search_keyword() -> None:
    request = _request().model_copy(
        update={
            "constraints": _request().constraints.model_copy(update={"interests": ["自然风光"]})
        }
    )
    task = _task().model_copy(update={"interests": ["自然风光"]})
    evidence = [
        _evidence(
            "ev-museum",
            Capability.POI,
            {"name": "城市博物馆", "type": "科教文化服务;博物馆;博物馆"},
        ),
        _evidence(
            "ev-lake",
            Capability.POI,
            {"name": "西湖", "type": "风景名胜;湖泊;湖泊"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-museum",
            external_id="museum",
            category=CandidateType.ATTRACTION,
            name="城市博物馆",
            price=0.0,
            provider="amap",
            data={"keyword": "景点", "type": "科教文化服务;博物馆;博物馆"},
        ),
        _candidate(
            "ev-lake",
            external_id="lake",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=50.0,
            provider="amap",
            data={"keyword": "景点", "type": "风景名胜;湖泊;湖泊"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(request, task, evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    attractions = [
        item
        for day in itinerary.days
        for item in day.items
        if item.kind is ItineraryItemType.ATTRACTION
    ]
    assert attractions
    assert attractions[0].title == "西湖"


def test_planner_marks_lowest_room_type_hotel_price_as_unconfirmed() -> None:
    evidence = [
        _evidence(
            "ev-hotel-lowest",
            Capability.HOTEL,
            {"price": 25, "price_basis": "lowest_room_type_price"},
        )
    ]
    candidates = [
        _candidate(
            "ev-hotel-lowest",
            external_id="hotel-lowest",
            category=CandidateType.HOTEL,
            name="低价床位酒店",
            price=25.0,
            provider="fliggy",
            data={"price_basis": "lowest_room_type_price"},
        )
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    hotel_items = [
        item for day in itinerary.days for item in day.items if item.kind is ItineraryItemType.HOTEL
    ]
    assert len(hotel_items) == 1
    hotel = hotel_items[0]
    assert hotel.cost_known is False
    assert hotel.cost == 25.0
    assert any("最低价房型起价" in note and "床位房" in note for note in hotel.notes)
    hotel_lines = [line for line in itinerary.budget.lines if line.source_item_id == hotel.item_id]
    assert hotel_lines and hotel_lines[0].cost_known is False
    assert hotel_lines[0].amount == 25.0
    assert "低价床位酒店" in itinerary.budget.unconfirmed_labels
    assert itinerary.budget.total == 0.0
    assert itinerary.budget.estimated_total > 0.0
    assert itinerary.budget.reference_total == itinerary.budget.estimated_total


def test_planner_rejects_guide_articles_and_non_venue_candidates_as_rain_backup() -> None:
    evidence = [
        _evidence(
            "ev-weather-rain",
            Capability.WEATHER,
            {"date": "2026-12-20", "dayweather": "大雨"},
        ),
        _evidence(
            "ev-web-guide",
            Capability.WEB,
            {"name": "杭州旅游攻略：博物馆必去榜单", "url": "http://guide.example.com/1"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-web-guide",
            external_id="guide-1",
            category=CandidateType.ATTRACTION,
            name="杭州旅游攻略：博物馆必去榜单",
            price=None,
            provider="amap",
            summary="第三方攻略文章",
        ),
        _candidate(
            "ev-web-guide",
            external_id="other-1",
            category=CandidateType.OTHER,
            name="浙江省博物馆",
            price=0.0,
            provider="amap",
            data={"address": "杭州市上城区孤山路25号", "type": "博物馆"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    backup = itinerary.days[0].weather_backups[0]
    assert backup.is_fallback_missing is True
    assert backup.backup_name == ""
    assert "暂无合适室内备选" in backup.reason


def test_planner_sets_return_transport_item_city_to_destination() -> None:
    evidence = [
        _evidence("ev-train-out", Capability.TRAIN, {"direction": "outbound"}),
        _evidence("ev-train-back", Capability.TRAIN, {"direction": "return"}),
        _evidence("ev-attr", Capability.POI, {"name": "西湖"}),
    ]
    candidates = [
        _candidate(
            "ev-train-out",
            external_id="C1-上海-杭州",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="C1",
            price=50.0,
            provider="12306",
            data={"direction": "outbound", "departure_time": "07:00", "arrival_time": "08:30"},
        ),
        _candidate(
            "ev-train-back",
            external_id="return:C2-杭州-上海",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="C2",
            price=50.0,
            provider="12306",
            data={
                "direction": "return",
                "departure_time": "15:00",
                "arrival_time": "16:30",
                "city": "上海",
            },
        ),
        _candidate(
            "ev-attr",
            external_id="attr",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
        ),
    ]
    for candidate in candidates:
        if candidate.external_id == "return:C2-杭州-上海":
            candidate.city = "上海"

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    return_items = [
        item
        for day in itinerary.days
        for item in day.items
        if item.kind is ItineraryItemType.TRANSPORT and item.title.startswith("返程")
    ]
    assert return_items
    assert return_items[0].city == "杭州"


def test_planner_hotel_siting_uses_matching_poi_detail_evidence_coordinates() -> None:
    evidence = [
        _evidence("ev-attr", Capability.POI, {"name": "西湖"}),
        _evidence(
            "ev-attr-detail",
            Capability.POI_DETAIL,
            {"external_id": "B0WESTLAKE", "name": "西湖", "location": "120.150,30.250"},
        ),
        _evidence(
            "ev-hotel-near",
            Capability.HOTEL,
            {"price": 180, "location": "120.151,30.251"},
        ),
        _evidence(
            "ev-hotel-far",
            Capability.HOTEL,
            {"price": 48, "location": "120.270,30.310"},
        ),
    ]
    candidates = [
        _candidate(
            "ev-attr",
            external_id="B0WESTLAKE",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
            provider="amap",
        ),
        _candidate(
            "ev-hotel-far",
            external_id="hotel-far",
            category=CandidateType.HOTEL,
            name="远郊便宜酒店",
            price=48.0,
            provider="fliggy",
            data={"location": "120.270,30.310"},
        ),
        _candidate(
            "ev-hotel-near",
            external_id="hotel-near",
            category=CandidateType.HOTEL,
            name="湖滨酒店",
            price=180.0,
            provider="fliggy",
            data={"location": "120.151,30.251"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    hotel = next(
        item for day in itinerary.days for item in day.items if item.kind is ItineraryItemType.HOTEL
    )
    assert hotel.title == "湖滨酒店"


def test_planner_hotel_siting_uses_city_geocode_fallback_without_attraction_coords() -> None:
    evidence = [
        _evidence("ev-attr", Capability.POI, {"name": "将台山"}),
        _evidence(
            "ev-city-geocode",
            Capability.GEOCODE,
            {"city": "杭州市", "level": "市", "location": "120.210,30.246"},
        ),
        _evidence(
            "ev-hotel-near",
            Capability.HOTEL,
            {"price": 80, "location": "120.200,30.288"},
        ),
        _evidence(
            "ev-hotel-far",
            Capability.HOTEL,
            {"price": 32, "location": "120.096,30.328"},
        ),
    ]
    evidence[1].query = "杭州 杭州"
    candidates = [
        _candidate(
            "ev-attr",
            external_id="attr",
            category=CandidateType.ATTRACTION,
            name="将台山",
            price=0.0,
            provider="amap",
        ),
        _candidate(
            "ev-hotel-far",
            external_id="hotel-far",
            category=CandidateType.HOTEL,
            name="远郊便宜酒店",
            price=32.0,
            provider="fliggy",
            data={"location": "120.096,30.328"},
        ),
        _candidate(
            "ev-hotel-near",
            external_id="hotel-near",
            category=CandidateType.HOTEL,
            name="城区酒店",
            price=80.0,
            provider="fliggy",
            data={"location": "120.200,30.288"},
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)
    itinerary = result.itinerary
    assert itinerary is not None
    hotel = next(
        item for day in itinerary.days for item in day.items if item.kind is ItineraryItemType.HOTEL
    )
    assert hotel.title == "城区酒店"
    assert "住宿区位说明" in " ".join(hotel.notes)


def test_planner_rolls_overnight_transport_arrival_to_next_day() -> None:
    evidence = [
        _evidence("ev-train-out", Capability.TRAIN, {"direction": "outbound"}),
        _evidence("ev-train-back", Capability.TRAIN, {"direction": "return"}),
        _evidence("ev-attr", Capability.POI, {"name": "西湖"}),
    ]
    candidates = [
        _candidate(
            "ev-train-out",
            external_id="G7301-上海-杭州",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="G7301 上海→杭州",
            price=73.0,
            provider="12306",
            data={
                "direction": "outbound",
                "departure_time": "07:30",
                "arrival_time": "09:30",
            },
        ),
        _candidate(
            "ev-train-back",
            external_id="return:D11-杭州-上海",
            category=CandidateType.INTERCITY_TRANSPORT,
            name="D11",
            price=60.0,
            provider="12306",
            data={
                "direction": "return",
                "departure_time": "21:15",
                "arrival_time": "09:45",
            },
        ),
        _candidate(
            "ev-attr",
            external_id="attr-1",
            category=CandidateType.ATTRACTION,
            name="西湖",
            price=0.0,
        ),
    ]

    result = PlannerAgent().generate_itinerary(_request(), _task(), evidence, candidates)

    assert result.itinerary is not None
    return_item = next(
        item
        for day in result.itinerary.days
        for item in day.items
        if item.kind is ItineraryItemType.TRANSPORT and item.title.startswith("返程")
    )
    assert return_item.end_at is not None
    assert return_item.end_at > return_item.start_at
    assert (return_item.end_at.date() - return_item.start_at.date()).days == 1
