"""Tests for ReAct evidence gap filling in the Research agent."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from test_llm_integration import FakeChatModel

from travel_agent.agents.react import ReactAction, ReactActionType, ReactPolicy
from travel_agent.agents.research import ResearchAgent
from travel_agent.domain.enums import (
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    ResearchStatus,
)
from travel_agent.domain.models import (
    Budget,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
)
from travel_agent.domain.protocols import ResearchTask
from travel_agent.tools import (
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def _gateway(*tools: Any) -> ToolGateway:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    return ToolGateway(registry, max_retries=0)


def _task() -> ResearchTask:
    return ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        ),
        origin="上海",
        travelers=2,
        required_capabilities=[Capability.WEATHER],
    )


def _policy(**overrides: Any) -> ReactPolicy:
    values: dict[str, Any] = {
        "max_steps": 3,
        "max_tool_calls": 3,
        "timeout_seconds": 10.0,
        "allowed_capabilities": [Capability.WEATHER, Capability.POI],
    }
    values.update(overrides)
    return ReactPolicy(**values)


async def test_research_react_fills_failed_weather_gap() -> None:
    weather_tool = make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        properties={
            "city": {"type": "string"},
            "start_date": {"type": "string"},
            "days": {"type": "integer"},
        },
        required=["city"],
        responses=[
            RuntimeError("weather backend down"),
            [
                {
                    "date": "2026-12-20",
                    "dayweather": "小雨",
                    "city": "杭州",
                }
            ],
        ],
        max_retries=0,
    )
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-weather",
                params={"city": "杭州", "start_date": "2026-12-20", "days": 3},
                reason="天气查询失败后重试",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="天气证据已补齐"),
        ]
    )
    agent = ResearchAgent(
        _gateway(weather_tool),
        model=model,
        policy=_policy(),
    )
    context = ToolContext(scopes=["travel:read"], node="research")

    result = await agent.run(_task(), context)

    assert result.status is ResearchStatus.PARTIAL
    assert weather_tool.call_count == 2
    assert any(item.capability is Capability.WEATHER for item in result.evidence)
    assert any("weather backend down" in warning for warning in result.warnings)
    assert model.calls and "杭州" in model.calls[0]


async def test_research_react_model_failure_keeps_deterministic_result() -> None:
    weather_tool = make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=RuntimeError("weather backend down"),
        max_retries=0,
    )
    model = FakeChatModel(responses=[RuntimeError("react model down")])
    agent = ResearchAgent(
        _gateway(weather_tool),
        model=model,
        policy=_policy(),
    )

    result = await agent.run(_task())

    assert result.status is ResearchStatus.FAILED
    assert weather_tool.call_count == 1
    assert result.evidence == []
    assert any("回退确定性流程" in warning for warning in result.warnings)


def _rainy_itinerary() -> Itinerary:
    return Itinerary(
        trip_id="trip-react-enrich",
        revision=1,
        title="杭州一日",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 20),
        ),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="杭州",
                items=[
                    ItineraryItem(
                        item_id="item-free",
                        kind=ItineraryItemType.FREE_TIME,
                        title="西湖自由活动",
                        start_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
                        end_at=datetime(2026, 12, 20, 11, 0, tzinfo=UTC),
                        city="杭州",
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                ],
            )
        ],
        budget=Budget(),
    )


async def test_enrichment_react_finds_actionable_rainy_day_backup() -> None:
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
                    "id": "B0MUSEUM001",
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
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-pois",
                params={"city": "杭州", "keyword": "博物馆"},
                reason="寻找雨天室内备选",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="找到室内备选"),
        ]
    )
    agent = ResearchAgent(
        _gateway(poi_tool),
        model=model,
        policy=_policy(),
    )
    itinerary = _rainy_itinerary()
    weather = Evidence(
        evidence_id="ev-weather-rain",
        provider="amap",
        capability=Capability.WEATHER,
        status=EvidenceStatus.LIVE,
        data={"date": "2026-12-20", "dayweather": "大雨"},
    )
    evidence_by_id = {weather.evidence_id: weather}

    updated, warnings = await agent._fill_enrichment_gaps(
        itinerary,
        _task(),
        None,
        [weather],
        [],
        ToolContext(scopes=["travel:read"], node="enrich"),
        evidence_by_id,
    )

    backups = updated.days[0].weather_backups
    assert backups
    assert backups[0].backup_name == "杭州博物馆"
    assert backups[0].address == "上城区粮道山18号"
    assert backups[0].is_fallback_missing is False
    assert backups[0].evidence_ids
    assert poi_tool.call_count == 1
    assert warnings == []


async def test_enrichment_without_react_uses_deterministic_indoor_poi_fallback() -> None:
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
                    "id": "B0MUSEUM001",
                    "name": "杭州博物馆",
                    "address": "上城区粮道山18号",
                    "location": "120.16,30.24",
                    "city": "杭州",
                }
            ]
        },
        max_retries=0,
    )
    agent = ResearchAgent(_gateway(poi_tool))
    itinerary = _rainy_itinerary()
    weather = Evidence(
        evidence_id="ev-weather-rain",
        provider="amap",
        capability=Capability.WEATHER,
        status=EvidenceStatus.LIVE,
        data={"date": "2026-12-20", "dayweather": "大雨"},
    )
    evidence_by_id = {weather.evidence_id: weather}

    updated, warnings = await agent._fill_enrichment_gaps(
        itinerary,
        _task(),
        None,
        [weather],
        [],
        ToolContext(scopes=["travel:read"], node="enrich"),
        evidence_by_id,
    )

    backup = updated.days[0].weather_backups[0]
    assert backup.backup_name == "杭州博物馆"
    assert backup.address == "上城区粮道山18号"
    assert backup.is_fallback_missing is False
    assert poi_tool.call_count == 1
    assert poi_tool.calls[0][0] == {"city": "杭州", "keyword": "博物馆"}
    assert warnings == []


async def test_research_react_retries_missing_hotel_candidate() -> None:
    hotel_tool = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={
            "city": {"type": "string"},
            "check_in": {"type": "string"},
            "check_out": {"type": "string"},
            "guests": {"type": "integer"},
        },
        required=["city", "check_in", "check_out", "guests"],
        responses=[
            RuntimeError("hotel backend down"),
            {
                "hotels": [
                    {
                        "hotel_id": "H1",
                        "hotel_name": "西湖酒店",
                        "price": 500,
                        "city": "杭州",
                    }
                ]
            },
        ],
        max_retries=0,
    )
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-hotels",
                params={
                    "city": "杭州",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-22",
                    "guests": 2,
                },
                reason="酒店候选缺失，重试查询",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="酒店候选已补齐"),
        ]
    )
    task = _task()
    task = task.model_copy(
        update={"required_capabilities": [Capability.HOTEL]}
    )
    policy = ReactPolicy(
        max_steps=3,
        max_tool_calls=3,
        timeout_seconds=10.0,
        allowed_capabilities=[Capability.HOTEL],
    )
    agent = ResearchAgent(
        _gateway(hotel_tool),
        model=model,
        policy=policy,
    )

    result = await agent.run(task)

    assert result.status is ResearchStatus.PARTIAL
    assert hotel_tool.call_count == 2
    hotel_candidates = [
        candidate
        for candidate in result.candidates
        if candidate.category.value == "hotel"
    ]
    assert hotel_candidates and hotel_candidates[0].name == "西湖酒店"


def _attraction_tools() -> tuple[Any, Any]:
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
                    "id": "B0WESTLAKE",
                    "name": "西湖",
                    "address": "杭州市西湖区龙井路1号",
                    "city": "杭州",
                }
            ]
        },
        max_retries=0,
    )
    web_tool = make_fake_tool(
        name="search-web",
        capability=Capability.WEB,
        properties={
            "query": {"type": "string"},
            "max_results": {"type": "integer"},
        },
        required=["query"],
        responses=[
            [],
            [
                {
                    "title": "杭州西湖景点介绍",
                    "url": "https://example.com/xihu-intro",
                    "content": "西湖是杭州著名的自然风光景点，适合散步、骑行与欣赏湖景。",
                }
            ],
        ],
        max_retries=0,
    )
    return poi_tool, web_tool


async def test_research_react_uses_tavily_to_supplement_attraction_intro() -> None:
    poi_tool, web_tool = _attraction_tools()
    task = _task().model_copy(
        update={"required_capabilities": [Capability.POI, Capability.WEB]}
    )
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-web",
                params={"query": "杭州 西湖 景点介绍 攻略", "max_results": 3},
                reason="补充景点介绍",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="已补充景点介绍"),
        ]
    )
    policy = ReactPolicy(
        max_steps=3,
        max_tool_calls=3,
        timeout_seconds=10.0,
        allowed_capabilities=[Capability.POI, Capability.WEB],
    )
    agent = ResearchAgent(
        _gateway(poi_tool, web_tool),
        model=model,
        policy=policy,
    )

    result = await agent.run(task, ToolContext(scopes=["travel:read"], node="research"))

    assert web_tool.call_count == 2
    web_evidence = [
        item for item in result.evidence if item.capability is Capability.WEB
    ]
    assert web_evidence
    assert any(
        "自然风光景点" in str(item.data.get("content", ""))
        for item in web_evidence
    )
    assert model.calls
    assert "景点缺少介绍信息" in model.calls[0]
    assert "search-web" in model.calls[0]
    assert web_tool.calls[1][0]["query"] == "杭州 西湖 景点介绍 攻略"


async def test_research_without_react_queries_tavily_for_missing_attraction_intro() -> None:
    poi_tool, web_tool = _attraction_tools()
    task = _task().model_copy(
        update={"required_capabilities": [Capability.POI, Capability.WEB]}
    )

    result = await ResearchAgent(_gateway(poi_tool, web_tool)).run(task)

    assert web_tool.call_count == 2
    assert any(
        item.capability is Capability.WEB
        and "自然风光景点" in str(item.data.get("content", ""))
        for item in result.evidence
    )
    assert web_tool.calls[1][0]["query"] == "杭州 西湖 景点介绍 攻略"
