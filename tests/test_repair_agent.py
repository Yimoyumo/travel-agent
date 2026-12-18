"""Tests for ReAct repair agents, proposals and deterministic application."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from test_llm_integration import FakeChatModel

from travel_agent.agents.planner.repair_agent import RepairAgent
from travel_agent.agents.planner.repair_agent import (
    _summarize_candidates as summarize_repair_candidates,
)
from travel_agent.agents.planner.repair_agent import (
    _summarize_evidence as summarize_repair_evidence,
)
from travel_agent.agents.planner.repair_models import (
    RepairOperation,
    RepairProposal,
)
from travel_agent.agents.planner.repair_ops import apply_repair_proposal
from travel_agent.agents.react import ReactAction, ReactActionType, ReactPolicy
from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    RepairOperationType,
    ValidationStatus,
)
from travel_agent.domain.models import (
    Budget,
    BudgetRange,
    Candidate,
    Constraints,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.domain.protocols import ResearchTask
from travel_agent.services.scheduler import CHINA_TZ
from travel_agent.tools import (
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def _request() -> TravelRequest:
    return TravelRequest(
        request_id="req-repair-001",
        raw_input="2026年12月20日从上海去杭州玩2天，2人，预算5000元，喜欢博物馆",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 21),
            ),
            travelers=2,
            trip_days=2,
            budget_range=BudgetRange(min_amount=1000, max_amount=5000),
        ),
    )


def _task() -> ResearchTask:
    return ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
        ),
        origin="上海",
        travelers=2,
    )


def _evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-old-attraction",
            provider="amap",
            capability=Capability.POI,
            status=EvidenceStatus.LIVE,
            data={"id": "B0OLD", "name": "伍公山", "city": "杭州"},
            title="伍公山",
        ),
        Evidence(
            evidence_id="ev-museum",
            provider="amap",
            capability=Capability.POI,
            status=EvidenceStatus.LIVE,
            data={
                "id": "B0MUSEUM",
                "name": "杭州博物馆",
                "address": "上城区粮道山18号",
                "location": "120.16,30.24",
                "city": "杭州",
            },
            title="杭州博物馆",
        ),
        Evidence(
            evidence_id="ev-hotel",
            provider="fliggy",
            capability=Capability.HOTEL,
            status=EvidenceStatus.LIVE,
            data={
                "id": "H1",
                "hotel_name": "西湖酒店",
                "address": "西湖区湖滨路1号",
                "city": "杭州",
            },
            title="西湖酒店",
        ),
    ]


def _candidates() -> list[Candidate]:
    return [
        Candidate(
            provider="amap",
            external_id="B0MUSEUM",
            category=CandidateType.ATTRACTION,
            name="杭州博物馆",
            city="杭州",
            price=0.0,
            information_status=InformationStatus.LIVE_VERIFIED,
            evidence_ids=["ev-museum"],
            data={
                "id": "B0MUSEUM",
                "name": "杭州博物馆",
                "address": "上城区粮道山18号",
                "location": "120.16,30.24",
                "city": "杭州",
            },
        ),
        Candidate(
            provider="fliggy",
            external_id="H1",
            category=CandidateType.HOTEL,
            name="西湖酒店",
            city="杭州",
            price=500.0,
            information_status=InformationStatus.LIVE_VERIFIED,
            evidence_ids=["ev-hotel"],
            data={
                "id": "H1",
                "hotel_name": "西湖酒店",
                "address": "西湖区湖滨路1号",
                "city": "杭州",
            },
        ),
    ]


def _itinerary() -> Itinerary:
    return Itinerary(
        trip_id="trip-repair-001",
        revision=1,
        title="杭州 2 日行程",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
        ),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="杭州",
                items=[
                    ItineraryItem(
                        item_id="attraction-1",
                        kind=ItineraryItemType.ATTRACTION,
                        title="伍公山",
                        start_at=datetime(2026, 12, 20, 10, 30, tzinfo=CHINA_TZ),
                        end_at=datetime(2026, 12, 20, 12, 30, tzinfo=CHINA_TZ),
                        city="杭州",
                        provider="amap",
                        external_id="B0OLD",
                        evidence_ids=["ev-old-attraction"],
                        information_status=InformationStatus.LIVE_VERIFIED,
                        cost=30.0,
                        cost_known=True,
                        currency="CNY",
                    )
                ],
            ),
            ItineraryDay(
                day=2,
                date=date(2026, 12, 21),
                title="杭州",
                items=[
                    ItineraryItem(
                        item_id="free-2",
                        kind=ItineraryItemType.FREE_TIME,
                        title="自由活动",
                        start_at=datetime(2026, 12, 21, 9, 0, tzinfo=CHINA_TZ),
                        end_at=datetime(2026, 12, 21, 11, 0, tzinfo=CHINA_TZ),
                        city="杭州",
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                ],
            ),
        ],
        budget=Budget(),
    )


def _validation() -> ValidationReport:
    return ValidationReport(
        status=ValidationStatus.NEEDS_REPAIR,
        revision=1,
        hard_errors=[
            ValidationIssue(
                code="semantic_weather_outdoor_conflict",
                message="第 1 天大雨却安排户外伍公山",
                layer=ErrorLayer.SEMANTIC,
                item_id="attraction-1",
                suggested_fix="改为室内博物馆",
            ),
            ValidationIssue(
                code="semantic_missing_accommodation",
                message="跨夜行程缺少住宿",
                layer=ErrorLayer.SEMANTIC,
                suggested_fix="补充第 1 天住宿",
            ),
        ],
        warnings=[],
    )


def _gateway(*tools: Any) -> ToolGateway:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    return ToolGateway(registry, max_retries=0)


def _policy(**overrides: Any) -> ReactPolicy:
    values: dict[str, Any] = {
        "max_steps": 3,
        "max_tool_calls": 3,
        "timeout_seconds": 10.0,
        "allowed_capabilities": [Capability.POI, Capability.HOTEL, Capability.WEATHER],
    }
    values.update(overrides)
    return ReactPolicy(**values)


def test_apply_repair_proposal_replaces_adds_and_rebuilds_budget() -> None:
    evidence = _evidence()
    candidates = _candidates()
    proposal = RepairProposal(
        summary="换室内博物馆、补住宿和雨天备选",
        operations=[
            RepairOperation(
                action=RepairOperationType.REPLACE_ITEM,
                item_id="attraction-1",
                candidate_ref="amap:B0MUSEUM",
                reason="雨天改室内",
            ),
            RepairOperation(
                action=RepairOperationType.ADD_ITEM,
                day=1,
                start_time="15:00",
                end_time="15:30",
                kind=ItineraryItemType.HOTEL,
                candidate_ref="fliggy:H1",
                reason="补住宿",
            ),
            RepairOperation(
                action=RepairOperationType.ADD_WEATHER_BACKUP,
                day=1,
                candidate_ref="amap:B0MUSEUM",
                reason="雨天室内备选",
            ),
            RepairOperation(
                action=RepairOperationType.SHIFT_TIME,
                item_id="attraction-1",
                start_time="09:00",
                end_time="11:00",
                reason="提前参观",
            ),
        ],
    )

    application = apply_repair_proposal(
        proposal,
        itinerary=_itinerary(),
        evidence=evidence,
        candidates=candidates,
        request=_request(),
        task=_task(),
        next_revision=2,
        change_reason="修复天气与住宿",
    )

    assert application.applied_operations == 3
    assert any("天气备选不能与主行程重复" in warning for warning in application.warnings)
    itinerary = application.itinerary
    assert itinerary.revision == 2
    assert itinerary.change_reason == "修复天气与住宿"
    day1_items = itinerary.days[0].items
    assert len(day1_items) == 2
    attraction = day1_items[0]
    assert attraction.item_id == "repair-2-attraction-B0MUSEUM"
    assert "attraction-1" not in attraction.item_id
    assert attraction.title == "杭州博物馆"
    assert attraction.evidence_ids == ["ev-museum"]
    assert attraction.cost_known is True
    assert attraction.cost == 0.0
    assert attraction.longitude == 120.16
    assert attraction.latitude == 30.24
    assert attraction.start_at.astimezone(CHINA_TZ).hour == 9
    hotel = day1_items[1]
    assert hotel.kind is ItineraryItemType.HOTEL
    assert hotel.title == "西湖酒店"
    assert hotel.cost == 500.0
    assert hotel.evidence_ids == ["ev-hotel"]
    assert itinerary.days[0].weather_backups == []
    assert not any("第 1 天有雨" in risk for risk in itinerary.risks)
    assert not any("第 1 天天气尚未确认" in risk for risk in itinerary.risks)
    assert itinerary.budget.total == 500.0
    assert itinerary.budget.limit == 5000.0
    assert itinerary.budget.within_budget is True


def test_repair_weather_backup_uses_forecast_and_skips_non_rainy_day() -> None:
    sunny_evidence = Evidence(
        evidence_id="ev-weather-sunny",
        provider="amap",
        capability=Capability.WEATHER,
        status=EvidenceStatus.LIVE,
        data={"date": "2026-12-20", "dayweather": "多云", "nightweather": "晴"},
        title=None,
    )
    proposed_backup = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.ADD_WEATHER_BACKUP,
                day=1,
                candidate_ref="amap:B0MUSEUM",
                reason="第 1 天无天气信息且 weather_backups 为空",
            )
        ]
    )
    sunny_application = apply_repair_proposal(
        proposed_backup,
        itinerary=_itinerary(),
        evidence=[*_evidence(), sunny_evidence],
        candidates=_candidates(),
        request=_request(),
        task=_task(),
        next_revision=2,
    )
    assert sunny_application.applied_operations == 0
    assert sunny_application.itinerary.days[0].weather_backups == []
    assert any("非雨天" in warning for warning in sunny_application.warnings)
    assert not any("有雨" in risk for risk in sunny_application.itinerary.risks)
    assert not any(
        "天气尚未确认" in risk for risk in sunny_application.itinerary.risks
    )

    rainy_evidence = Evidence(
        evidence_id="ev-weather-rainy",
        provider="amap",
        capability=Capability.WEATHER,
        status=EvidenceStatus.LIVE,
        data={"date": "2026-12-20", "dayweather": "大雨"},
        title=None,
    )
    rainy_application = apply_repair_proposal(
        proposed_backup,
        itinerary=_itinerary(),
        evidence=[*_evidence(), rainy_evidence],
        candidates=_candidates(),
        request=_request(),
        task=_task(),
        next_revision=2,
    )
    assert rainy_application.applied_operations == 1
    rainy_backup = rainy_application.itinerary.days[0].weather_backups[0]
    assert rainy_backup.weather == "大雨"
    assert "第 1 天有雨" in rainy_backup.reason
    assert "无天气信息" not in rainy_backup.reason
    assert any(
        "第 1 天有雨，已提供室内备选" in risk
        for risk in rainy_application.itinerary.risks
    )


def test_apply_repair_proposal_replaces_transport_identity_times_and_reminders() -> None:
    itinerary = _itinerary()
    old_item_id = "transport-1-C2403-上海虹桥-杭州西-06:42"
    old_transport = ItineraryItem(
        item_id=old_item_id,
        kind=ItineraryItemType.TRANSPORT,
        title="C2403",
        start_at=datetime(2026, 12, 20, 6, 42, tzinfo=CHINA_TZ),
        end_at=datetime(2026, 12, 20, 8, 7, tzinfo=CHINA_TZ),
        city="杭州",
        location="上海虹桥 06:42 → 杭州西 08:07",
        provider="12306",
        external_id="C2403-上海虹桥-杭州西-06:42",
        evidence_ids=["ev-old-attraction"],
        information_status=InformationStatus.LIVE_VERIFIED,
    )
    day1 = itinerary.days[0].model_copy(
        update={"items": [old_transport, *itinerary.days[0].items]}
    )
    old_risk = "城际交通票价、余票及座席信息待确认，请以 12306 或承运方为准：C2403"
    itinerary = itinerary.model_copy(
        update={
            "days": [day1, itinerary.days[1]],
            "risks": [old_risk],
            "pending_confirmations": [old_risk],
        }
    )
    train_evidence = Evidence(
        evidence_id="ev-train-g3091",
        provider="12306",
        capability=Capability.TRAIN,
        status=EvidenceStatus.LIVE,
        data={
            "id": "G3091-上海虹桥-杭州西-06:20",
            "name": "G3091",
            "summary": "上海虹桥 06:20 → 杭州西 08:07",
            "departure_time": "06:20",
            "arrival_time": "08:07",
        },
        title="G3091",
    )
    train_candidate = Candidate(
        provider="12306",
        external_id="G3091-上海虹桥-杭州西-06:20",
        category=CandidateType.INTERCITY_TRANSPORT,
        name="G3091",
        city="杭州",
        summary="上海虹桥 06:20 → 杭州西 08:07",
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=["ev-train-g3091"],
        data={"departure_time": "06:20", "arrival_time": "08:07"},
    )
    proposal = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.REPLACE_ITEM,
                item_id=old_item_id,
                candidate_ref="12306:G3091-上海虹桥-杭州西-06:20",
            )
        ]
    )

    application = apply_repair_proposal(
        proposal,
        itinerary=itinerary,
        evidence=[*_evidence(), train_evidence],
        candidates=[*_candidates(), train_candidate],
        request=_request(),
        task=_task(),
        next_revision=2,
    )

    assert application.applied_operations == 1
    updated = application.itinerary
    updated_transport = updated.days[0].items[0]
    assert updated_transport.item_id == "repair-2-transport-G3091-上海虹桥-杭州西-06:20"
    assert "C2403" not in updated_transport.item_id
    assert updated_transport.title == "G3091"
    assert updated_transport.external_id == "G3091-上海虹桥-杭州西-06:20"
    assert updated_transport.start_at.astimezone(CHINA_TZ).strftime("%H:%M") == "06:20"
    assert updated_transport.end_at is not None
    assert updated_transport.end_at.astimezone(CHINA_TZ).strftime("%H:%M") == "08:07"
    assert updated_transport.location == "上海虹桥 06:20 → 杭州西 08:07"
    assert old_risk not in updated.risks
    assert old_risk not in updated.pending_confirmations
    assert any("G3091" in risk for risk in updated.risks)
    budget_transport = [
        line for line in updated.budget.lines if line.source_item_id == updated_transport.item_id
    ]
    assert budget_transport and budget_transport[0].category.value == "transportation"


def test_apply_repair_proposal_rejects_unknown_candidate_and_missing_evidence() -> None:
    proposal = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.REPLACE_ITEM,
                item_id="attraction-1",
                candidate_ref="amap:NOT-FOUND",
            )
        ]
    )
    application = apply_repair_proposal(
        proposal,
        itinerary=_itinerary(),
        evidence=_evidence(),
        candidates=_candidates(),
        request=_request(),
        task=_task(),
        next_revision=2,
    )

    assert application.applied_operations == 0
    assert application.itinerary.revision == 1
    assert any("不存在的候选" in warning for warning in application.warnings)

    orphan = Candidate(
        provider="amap",
        external_id="ORPHAN",
        category=CandidateType.ATTRACTION,
        name="无证据场馆",
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=["ev-missing"],
    )
    proposal = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.REPLACE_ITEM,
                item_id="attraction-1",
                candidate_ref="amap:ORPHAN",
            )
        ]
    )
    application = apply_repair_proposal(
        proposal,
        itinerary=_itinerary(),
        evidence=_evidence(),
        candidates=[*_candidates(), orphan],
        request=_request(),
        task=_task(),
        next_revision=2,
    )
    assert application.applied_operations == 0
    assert any("缺少可用证据" in warning for warning in application.warnings)


def test_apply_repair_proposal_supports_add_note_and_remove_item() -> None:
    proposal = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.ADD_NOTE,
                item_id="attraction-1",
                note="雨天改期规则：遇大雨改为室内",
            ),
            RepairOperation(
                action=RepairOperationType.REMOVE_ITEM,
                item_id="free-2",
            ),
        ]
    )
    application = apply_repair_proposal(
        proposal,
        itinerary=_itinerary(),
        evidence=_evidence(),
        candidates=_candidates(),
        request=_request(),
        task=_task(),
        next_revision=2,
    )

    assert application.applied_operations == 2
    assert "雨天改期规则：遇大雨改为室内" in application.itinerary.days[0].items[0].notes
    assert application.itinerary.days[1].items == []


def test_apply_repair_proposal_sanitizes_internal_refs_and_clips_long_notes() -> None:
    long_note = (
        "返程建议：可考虑候选 12306:return:G688-杭州西-上海虹桥-14:12 "
        "或 12306:return:C3228-杭州东-上海虹桥-14:34。"
        + "请提前确认车站与到站缓冲，避免临时改签造成延误。" * 12
    )
    proposal = RepairProposal(
        operations=[
            RepairOperation(
                action=RepairOperationType.ADD_NOTE,
                item_id="attraction-1",
                note=long_note,
            )
        ]
    )

    application = apply_repair_proposal(
        proposal,
        itinerary=_itinerary(),
        evidence=_evidence(),
        candidates=_candidates(),
        request=_request(),
        task=_task(),
        next_revision=2,
    )

    assert application.applied_operations == 1
    stored = application.itinerary.days[0].items[0].notes[0]
    assert stored.startswith("返程建议")
    assert "12306:" not in stored
    assert len(stored) <= 221


async def test_repair_agent_finds_candidate_with_react_and_applies_proposal() -> None:
    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={
            "city": {"type": "string"},
            "keyword": {"type": "string"},
        },
        required=["city", "keyword"],
        default_response={
            "pois": [
                {
                    "id": "B0MUSEUM",
                    "name": "杭州博物馆",
                    "address": "上城区粮道山18号",
                    "location": "120.16,30.24",
                    "city": "杭州",
                }
            ]
        },
        max_retries=0,
    )
    model = FakeChatModel(
        responses=[
            ReactAction(action=ReactActionType.FINISH, reason="定向补查已找到博物馆"),
            RepairProposal(
                summary="雨天改室内博物馆并补住宿",
                operations=[
                    RepairOperation(
                        action=RepairOperationType.REPLACE_ITEM,
                        item_id="attraction-1",
                        candidate_ref="search-pois:B0MUSEUM",
                    ),
                    RepairOperation(
                        action=RepairOperationType.ADD_ITEM,
                        day=1,
                        start_time="15:00",
                        end_time="15:30",
                        kind=ItineraryItemType.HOTEL,
                        candidate_ref="fliggy:H1",
                    ),
                    RepairOperation(
                        action=RepairOperationType.ADD_WEATHER_BACKUP,
                        day=1,
                        candidate_ref="search-pois:B0MUSEUM",
                    ),
                ],
            ),
        ]
    )
    agent = RepairAgent(
        gateway=_gateway(poi_tool),
        model=model,
        policy=_policy(),
    )

    outcome = await agent.repair(
        request=_request(),
        task=_task(),
        previous=_itinerary(),
        validation=_validation(),
        approval=None,
        evidence=_evidence(),
        candidates=_candidates(),
        next_revision=2,
    )

    assert outcome is not None
    assert outcome.applied_operations == 2
    assert outcome.stop_reason == "finished"
    assert outcome.itinerary.days[0].items[0].title == "杭州博物馆"
    assert outcome.itinerary.days[0].items[0].evidence_ids
    assert outcome.itinerary.days[0].weather_backups == []
    assert any("天气备选不能与主行程重复" in warning for warning in outcome.warnings)
    assert outcome.itinerary.revision == 2
    assert any(item.evidence_id for item in outcome.evidence)
    assert any(candidate.external_id == "B0MUSEUM" for candidate in outcome.candidates)
    assert poi_tool.call_count == 1
    assert len(model.calls) == 2
    assert "fliggy:H1" in model.calls[1]


async def test_repair_agent_pre_queries_hotel_and_indoor_candidates() -> None:
    hotel_tool = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={
            "city": {"type": "string"},
            "check_in": {"type": "string"},
            "check_out": {"type": "string"},
            "guests": {"type": "integer"},
            "poi_name": {"type": "string"},
            "sort": {"type": "string"},
        },
        required=["city", "check_in", "check_out", "guests"],
        default_response={
            "hotels": [
                {
                    "hotel_id": "H9",
                    "hotel_name": "湖畔酒店",
                    "price": 600,
                    "price_basis": "lowest_room_type_price",
                    "city": "杭州",
                    "address": "上城区湖滨路9号",
                }
            ]
        },
        max_retries=0,
    )
    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={
            "city": {"type": "string"},
            "keyword": {"type": "string"},
        },
        required=["city", "keyword"],
        default_response={
            "pois": [
                {
                    "id": "B0MUSEUM",
                    "name": "杭州博物馆",
                    "address": "上城区粮道山18号",
                    "location": "120.16,30.24",
                    "city": "杭州",
                }
            ]
        },
        max_retries=0,
    )
    model = FakeChatModel(
        responses=[
            ReactAction(action=ReactActionType.FINISH, reason="定向补查已完成"),
            RepairProposal(
                summary="补充住宿与雨天室内备选",
                operations=[
                    RepairOperation(
                        action=RepairOperationType.ADD_ITEM,
                        day=1,
                        start_time="15:00",
                        end_time="15:30",
                        kind=ItineraryItemType.HOTEL,
                        candidate_ref="search-hotels:H9",
                    ),
                    RepairOperation(
                        action=RepairOperationType.ADD_WEATHER_BACKUP,
                        day=1,
                        candidate_ref="search-pois:B0MUSEUM",
                    ),
                ],
            ),
        ]
    )
    agent = RepairAgent(
        gateway=_gateway(hotel_tool, poi_tool),
        model=model,
        policy=_policy(),
    )

    outcome = await agent.repair(
        request=_request(),
        task=_task(),
        previous=_itinerary(),
        validation=_validation(),
        approval=None,
        evidence=_evidence(),
        candidates=_candidates(),
        next_revision=2,
    )

    assert outcome is not None
    assert outcome.applied_operations == 2
    assert hotel_tool.call_count == 1
    assert poi_tool.call_count == 1
    hotel_tool_params = hotel_tool.calls[0][0]
    assert hotel_tool_params == {
        "city": "杭州",
        "check_in": "2026-12-20",
        "check_out": "2026-12-21",
        "guests": 2,
        "poi_name": "伍公山",
        "sort": "distance_asc",
    }
    poi_tool_params = poi_tool.calls[0][0]
    assert poi_tool_params == {"city": "杭州", "keyword": "博物馆"}
    hotel_items = [
        item
        for item in outcome.itinerary.days[0].items
        if item.kind is ItineraryItemType.HOTEL
    ]
    assert hotel_items and hotel_items[0].title == "湖畔酒店"
    assert hotel_items[0].evidence_ids
    assert hotel_items[0].cost_known is False
    assert hotel_items[0].cost == 0.0
    assert any("最低价房型起价" in note for note in hotel_items[0].notes)
    backup = outcome.itinerary.days[0].weather_backups[0]
    assert backup.backup_name == "杭州博物馆"
    assert backup.is_fallback_missing is False
    assert len(model.calls) == 2
    assert "search-hotels:H9" in model.calls[1]
    assert "search-pois:B0MUSEUM" in model.calls[1]
    assert any(candidate.external_id == "H9" for candidate in outcome.candidates)
    assert any(candidate.external_id == "B0MUSEUM" for candidate in outcome.candidates)


async def test_repair_agent_returns_none_when_proposal_is_empty_or_invalid() -> None:
    model = FakeChatModel(
        responses=[
            ReactAction(action=ReactActionType.FINISH, reason="无需补查"),
            RepairProposal(summary="不修改", operations=[]),
        ]
    )
    agent = RepairAgent(
        gateway=_gateway(),
        model=model,
        policy=_policy(),
    )

    outcome = await agent.repair(
        request=_request(),
        task=_task(),
        previous=_itinerary(),
        validation=_validation(),
        approval=None,
        evidence=_evidence(),
        candidates=_candidates(),
        next_revision=2,
    )

    assert outcome is None


def test_repair_prompt_context_summarizes_candidate_and_evidence_facts() -> None:
    hotel = Candidate(
        provider="fliggy",
        external_id="H-VIEW",
        category=CandidateType.HOTEL,
        name="湖滨酒店",
        city="杭州",
        price=180.0,
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=["ev-hotel"],
        data={
            "price_basis": "lowest_room_type_price",
            "address": "杭州市上城区湖滨路1号",
            "interestsPoi": "近西湖",
            "city": "杭州",
        },
    )
    candidate_text = summarize_repair_candidates([hotel])
    assert "fliggy:H-VIEW" in candidate_text
    assert "价格口径=最低价房型起价" in candidate_text
    assert "地址=杭州市上城区湖滨路1号" in candidate_text
    assert "区位/类型=近西湖" in candidate_text

    evidence = [
        Evidence(
            evidence_id="ev-poi",
            provider="amap",
            capability=Capability.POI,
            title="南宋德寿宫遗址博物馆",
            status=EvidenceStatus.LIVE,
            data={
                "name": "南宋德寿宫遗址博物馆",
                "opening_hours": "09:30-17:00",
                "price": 0,
            },
        ),
        Evidence(
            evidence_id="ev-train",
            provider="12306",
            capability=Capability.TRAIN,
            title="G7301",
            status=EvidenceStatus.LIVE,
            data={"price": 73, "余票": {"二等座": "有", "一等座": "14"}, "历时": "1小时"},
        ),
    ]
    evidence_text = summarize_repair_evidence(evidence)
    assert "ev-poi" in evidence_text
    assert "开放时间=09:30-17:00" in evidence_text
    assert "ev-train" in evidence_text
    assert "余票=二等座=有,一等座=14" in evidence_text
    assert "历时=1小时" in evidence_text
