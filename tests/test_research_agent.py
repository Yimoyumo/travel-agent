"""ResearchAgent integration tests: MCP envelopes and two-phase queries."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from graph_support import make_complete_request

from travel_agent.agents import PlannerAgent, ResearchAgent
from travel_agent.agents.research import _PlannedCall
from travel_agent.domain import (
    ApprovalState,
    ApprovalStatus,
    CandidateType,
    Capability,
    DateRange,
    EvidenceStatus,
    InformationStatus,
    LinkType,
    ResearchStatus,
    ResearchTask,
)
from travel_agent.tools import (
    FakeTool,
    NormalizedMCPResult,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)
from travel_agent.tools.normalizers import normalize_mcp_result


def _poi_envelope(
    raw: dict[str, Any],
    *,
    fetched_at: datetime,
    warnings: list[str] | None = None,
    fallback_from: str | None = None,
    provider: str = "amap",
) -> NormalizedMCPResult:
    return normalize_mcp_result(
        raw,
        provider=provider,
        capability=Capability.POI,
        query="杭州 景点",
        fetched_at=fetched_at,
        ttl=3600,
        status=EvidenceStatus.LIVE,
        source_url="https://www.amap.com/place/B0POI001",
        action_url="https://uri.amap.com/marker?p=120.15,30.28",
        warnings=warnings,
        fallback_from=fallback_from,
    )


def _gateway(*tools: FakeTool) -> ToolGateway:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    return ToolGateway(registry, max_retries=0)


def _poi_tool(envelope: NormalizedMCPResult, *, cache_ttl_seconds: int = 0) -> FakeTool:
    return make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=envelope.model_dump(mode="json"),
        cache_ttl_seconds=cache_ttl_seconds,
        max_retries=0,
    )


def _stage2_task(
    required_capabilities: list[Capability],
    *,
    tool_budget: int = 16,
    destinations: list[str] | None = None,
    interests: list[str] | None = None,
) -> ResearchTask:
    return ResearchTask(
        destinations=destinations or ["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 24),
        ),
        origin="上海",
        travelers=2,
        interests=list(interests or []),
        required_capabilities=required_capabilities,
        tool_budget=tool_budget,
    )


def _empty_tool(
    name: str,
    capability: Capability,
    properties: dict[str, Any],
    required: list[str],
) -> FakeTool:
    return make_fake_tool(
        name=name,
        capability=capability,
        properties=properties,
        required=required,
        default_response=[],
        max_retries=0,
    )


async def test_research_agent_consumes_mcp_envelope_and_cache_downgrade() -> None:
    fetched_at = datetime(2026, 12, 15, 8, 30, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                    "price": 60,
                    "city": "杭州",
                }
            ]
        },
        fetched_at=fetched_at,
        warnings=["schema_warning: field mapped"],
        fallback_from="legacy-provider",
    )
    tool = _poi_tool(envelope, cache_ttl_seconds=60)
    gateway = _gateway(tool)
    agent = ResearchAgent(gateway)
    task = _stage2_task([Capability.POI])
    context = ToolContext(scopes=["travel:read"], node="research")

    first = await agent.run(task, context)

    assert first.status is ResearchStatus.SUCCESS
    assert len(first.evidence) == 1
    assert len(first.candidates) == 1
    first_evidence = first.evidence[0]
    first_candidate = first.candidates[0]
    assert first_evidence.provider == "amap"
    assert first_evidence.fetched_at == fetched_at
    assert first_evidence.ttl == 3600
    assert first_evidence.source_url == envelope.source_url
    assert first_evidence.action_url == envelope.action_url
    assert first_evidence.status is EvidenceStatus.LIVE
    assert first_candidate.provider == "amap"
    assert first_candidate.external_id == "B0POI001"
    assert first_candidate.fetched_at == fetched_at
    assert first_candidate.source_url == envelope.source_url
    assert first_candidate.action_url == envelope.action_url
    assert first_candidate.information_status is InformationStatus.LIVE_VERIFIED
    assert "schema_warning: field mapped" in first.warnings
    assert any(
        "fallback_from=legacy-provider" in warning for warning in first.warnings
    )

    second = await agent.run(task, context)

    assert len(second.evidence) == 1
    assert len(second.candidates) == 1
    assert second.evidence[0].status is EvidenceStatus.CACHED
    assert second.evidence[0].provider == "amap"
    assert second.evidence[0].fetched_at == fetched_at
    assert second.evidence[0].ttl == 3600
    assert second.evidence[0].source_url == envelope.source_url
    assert second.candidates[0].information_status is InformationStatus.CACHED_FRESH
    assert second.candidates[0].provider == "amap"
    assert second.candidates[0].fetched_at == fetched_at
    assert "schema_warning: field mapped" in second.warnings
    assert any(
        "fallback_from=legacy-provider" in warning for warning in second.warnings
    )
    assert tool.call_count == 1


async def test_research_two_phase_uses_poi_ids_and_coordinates() -> None:
    fetched_at = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    events: list[tuple[str, dict[str, Any]]] = []
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                    "city": "杭州",
                },
                {
                    "id": "B0POI002",
                    "name": "灵隐寺",
                    "location": "120.13,30.24",
                    "city": "杭州",
                },
                {
                    "id": "B0POI003",
                    "name": "河坊街",
                    "location": "120.17,30.25",
                    "city": "杭州",
                },
            ]
        },
        fetched_at=fetched_at,
    )

    def poi_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        events.append(("search-pois", dict(params)))
        return envelope.model_dump(mode="json")

    def ticket_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        events.append(("search-tickets", dict(params)))
        return [{"id": "ticket-1", "name": "西湖门票", "price": 60, "city": "杭州"}]

    def route_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        events.append(("search-route", dict(params)))
        return [{"id": "route-1", "name": "西湖→灵隐寺", "price": 0, "city": "杭州"}]

    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=poi_response,
        max_retries=0,
    )
    ticket_tool = make_fake_tool(
        name="search-tickets",
        capability=Capability.TICKET,
        properties={
            "poi_id": {"type": "string"},
            "date": {"type": "string"},
            "quantity": {"type": "integer", "minimum": 1},
        },
        required=["poi_id", "date", "quantity"],
        default_response=ticket_response,
        max_retries=0,
    )
    route_point_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "lng": {"type": "number"},
            "lat": {"type": "number"},
        },
        "required": ["name", "lng", "lat"],
        "additionalProperties": False,
    }
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": route_point_schema,
            "destination": route_point_schema,
            "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
        },
        required=["origin", "destination", "mode"],
        default_response=route_response,
        max_retries=0,
    )
    gateway = _gateway(poi_tool, ticket_tool, route_tool)
    agent = ResearchAgent(gateway)
    task = _stage2_task([Capability.POI, Capability.ROUTE, Capability.TICKET])
    context = ToolContext(scopes=["travel:read"], node="research")

    result = await agent.run(task, context)

    assert result.status is ResearchStatus.SUCCESS
    assert result.failed_capabilities == []
    assert events[0][0] == "search-pois"
    assert {event[0] for event in events[1:]} <= {"search-route", "search-tickets"}
    assert {event[0] for event in events[1:]} == {"search-route", "search-tickets"}

    assert ticket_tool.call_count == 2
    ticket_params = [params for params, _ in ticket_tool.calls]
    assert {params["poi_id"] for params in ticket_params} == {"B0POI001", "B0POI002"}
    assert all(params["poi_id"] != "杭州" for params in ticket_params)
    assert all(params["date"] == "2026-12-20" for params in ticket_params)
    assert all(params["quantity"] == 2 for params in ticket_params)

    assert route_tool.call_count == 1
    route_params = route_tool.calls[0][0]
    assert route_params["mode"] == "driving"
    assert isinstance(route_params["origin"], dict)
    assert isinstance(route_params["destination"], dict)
    assert route_params["origin"] == {"name": "西湖", "lng": 120.15, "lat": 30.28}
    assert route_params["destination"] == {
        "name": "灵隐寺",
        "lng": 120.13,
        "lat": 30.24,
    }
    assert any(item.provider == "amap" for item in result.evidence)
    assert any(item.provider == "search-tickets" for item in result.evidence)
    assert any(item.provider == "search-route" for item in result.evidence)


async def test_research_skips_route_when_poi_coordinates_are_missing() -> None:
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "city": "杭州"},
                {"id": "B0POI002", "name": "灵隐寺", "city": "杭州"},
            ]
        },
        fetched_at=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
    )
    poi_tool = _poi_tool(envelope)
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string"},
        },
        required=["origin", "destination", "mode"],
        default_response=[],
        max_retries=0,
    )
    gateway = _gateway(poi_tool, route_tool)
    agent = ResearchAgent(gateway)
    task = _stage2_task([Capability.POI, Capability.ROUTE])

    result = await agent.run(task)

    assert poi_tool.call_count == 1
    assert route_tool.call_count == 0
    assert Capability.ROUTE in result.failed_capabilities
    assert result.status is ResearchStatus.PARTIAL
    assert any(
        "缺少坐标" in warning and "ROUTE" in warning for warning in result.warnings
    )


async def test_research_two_phase_respects_tool_budget() -> None:
    fetched_at = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "location": "120.15,30.28"},
                {"id": "B0POI002", "name": "灵隐寺", "location": "120.13,30.24"},
            ]
        },
        fetched_at=fetched_at,
    )
    events: list[str] = []

    def poi_response(params: dict[str, Any], context: ToolContext) -> Any:
        del params, context
        events.append("search-pois")
        return envelope.model_dump(mode="json")

    def ticket_response(params: dict[str, Any], context: ToolContext) -> Any:
        del params, context
        events.append("search-tickets")
        return []

    def route_response(params: dict[str, Any], context: ToolContext) -> Any:
        del params, context
        events.append("search-route")
        return []

    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=poi_response,
        max_retries=0,
    )
    ticket_tool = make_fake_tool(
        name="search-tickets",
        capability=Capability.TICKET,
        properties={
            "poi_id": {"type": "string"},
            "date": {"type": "string"},
            "quantity": {"type": "integer"},
        },
        required=["poi_id", "date", "quantity"],
        default_response=ticket_response,
        max_retries=0,
    )
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string"},
        },
        required=["origin", "destination", "mode"],
        default_response=route_response,
        max_retries=0,
    )
    gateway = _gateway(poi_tool, ticket_tool, route_tool)
    agent = ResearchAgent(gateway)
    task = _stage2_task(
        [Capability.POI, Capability.ROUTE, Capability.TICKET],
        tool_budget=2,
    )

    result = await agent.run(task)

    assert len(events) == 2
    assert events[0] == "search-pois"
    assert poi_tool.call_count + ticket_tool.call_count + route_tool.call_count == 2
    assert any("工具预算" in warning for warning in result.warnings)
    assert route_tool.call_count + ticket_tool.call_count == 1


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
        Capability.ROUTE,
        Capability.TICKET,
        Capability.GEOCODE,
        Capability.POI_DETAIL,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
        Capability.NEARBY,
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
    assert freshness[Capability.POI_DETAIL] == 3600
    assert freshness[Capability.NEARBY] == 3600
    assert freshness[Capability.DISTANCE] == 600
    assert freshness[Capability.NAV_LINK] == 600
    assert freshness[Capability.TAXI_LINK] == 600
    assert freshness[Capability.PERSONAL_MAP] == 600
    assert Capability.REVERSE_GEOCODE not in freshness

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
        Capability.WEATHER,
        Capability.GEOCODE,
        Capability.ROUTE,
        Capability.TICKET,
        Capability.POI_DETAIL,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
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
    assert Capability.WEB not in task.required_capabilities
    assert Capability.NEARBY not in task.required_capabilities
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


async def test_research_geocode_calls_first_phase_per_destination() -> None:
    calls: list[dict[str, Any]] = []

    def geocode_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        calls.append(dict(params))
        return [
            {
                "name": params["address"],
                "address": f"浙江省{params['address']}市",
                "location": "120.15,30.28",
            }
        ]

    tool = make_fake_tool(
        name="geocode-address",
        capability=Capability.GEOCODE,
        properties={"address": {"type": "string"}, "city": {"type": "string"}},
        required=["address"],
        default_response=geocode_response,
        max_retries=0,
    )
    agent = ResearchAgent(_gateway(tool))
    task = _stage2_task(
        [Capability.GEOCODE],
        destinations=["杭州", "苏州"],
    )

    result = await agent.run(task)

    assert result.status is ResearchStatus.SUCCESS
    assert result.failed_capabilities == []
    assert calls == [
        {"address": "杭州", "city": "杭州"},
        {"address": "苏州", "city": "苏州"},
    ]
    assert len(result.evidence) == 2
    assert all(item.capability is Capability.GEOCODE for item in result.evidence)
    assert all(item.ttl == 86400 for item in result.evidence)
    assert result.candidates == []


async def test_research_second_phase_plans_new_amap_capabilities() -> None:
    fetched_at = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                    "city": "杭州",
                },
                {
                    "id": "B0POI002",
                    "name": "灵隐寺",
                    "location": "120.13,30.24",
                    "city": "杭州",
                },
            ]
        },
        fetched_at=fetched_at,
    )
    poi_tool = _poi_tool(envelope)
    poi_detail_tool = _empty_tool(
        "get-poi-detail",
        Capability.POI_DETAIL,
        {"poi_id": {"type": "string"}},
        ["poi_id"],
    )
    nearby_tool = _empty_tool(
        "search-nearby",
        Capability.NEARBY,
        {
            "keyword": {"type": "string"},
            "location": {"type": "string"},
            "radius": {"type": "integer"},
            "strategy": {"type": "integer"},
        },
        ["keyword", "location"],
    )
    distance_tool = _empty_tool(
        "measure-distance",
        Capability.DISTANCE,
        {
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string"},
        },
        ["origin", "destination"],
    )
    nav_tool = _empty_tool(
        "create-nav-link",
        Capability.NAV_LINK,
        {"lon": {"type": "number"}, "lat": {"type": "number"}},
        ["lon", "lat"],
    )
    taxi_tool = _empty_tool(
        "create-taxi-link",
        Capability.TAXI_LINK,
        {
            "slon": {"type": "number"},
            "slat": {"type": "number"},
            "sname": {"type": "string"},
            "dlon": {"type": "number"},
            "dlat": {"type": "number"},
            "dname": {"type": "string"},
        },
        ["dlon", "dlat", "dname"],
    )
    personal_map_tool = _empty_tool(
        "create-personal-map",
        Capability.PERSONAL_MAP,
        {"org_name": {"type": "string"}, "line_list": {"type": "array"}},
        ["org_name", "line_list"],
    )
    gateway = _gateway(
        poi_tool,
        poi_detail_tool,
        nearby_tool,
        distance_tool,
        nav_tool,
        taxi_tool,
        personal_map_tool,
    )
    task = _stage2_task(
        [
            Capability.POI,
            Capability.POI_DETAIL,
            Capability.NEARBY,
            Capability.DISTANCE,
            Capability.NAV_LINK,
            Capability.TAXI_LINK,
            Capability.PERSONAL_MAP,
        ],
        interests=["博物馆"],
        tool_budget=20,
    )

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.SUCCESS
    assert result.failed_capabilities == []
    assert poi_tool.call_count == 1

    poi_detail_params = [dict(params) for params, _ in poi_detail_tool.calls]
    assert poi_detail_params == [
        {"poi_id": "B0POI001"},
        {"poi_id": "B0POI002"},
    ]

    assert nearby_tool.call_count == 1
    assert nearby_tool.calls[0][0] == {
        "keyword": "博物馆",
        "location": "120.15,30.28",
        "radius": 2000,
    }

    assert distance_tool.call_count == 1
    assert distance_tool.calls[0][0] == {
        "origin": {"name": "西湖", "lng": 120.15, "lat": 30.28},
        "destination": {"name": "灵隐寺", "lng": 120.13, "lat": 30.24},
        "mode": "straight",
    }

    nav_params = [dict(params) for params, _ in nav_tool.calls]
    assert nav_params == [
        {"lon": 120.15, "lat": 30.28},
        {"lon": 120.13, "lat": 30.24},
    ]

    assert taxi_tool.call_count == 1
    assert taxi_tool.calls[0][0] == {
        "slon": 120.15,
        "slat": 30.28,
        "sname": "西湖",
        "dlon": 120.13,
        "dlat": 30.24,
        "dname": "灵隐寺",
    }

    assert personal_map_tool.call_count == 1
    assert personal_map_tool.calls[0][0] == {
        "org_name": "杭州行程点位",
        "line_list": [
            {
                "title": "推荐点位",
                "pointInfoList": [
                    {
                        "name": "西湖",
                        "lon": 120.15,
                        "lat": 30.28,
                        "poiId": "B0POI001",
                    },
                    {
                        "name": "灵隐寺",
                        "lon": 120.13,
                        "lat": 30.24,
                        "poiId": "B0POI002",
                    },
                ],
            }
        ],
    }


async def test_research_second_phase_records_failures_for_missing_coordinates() -> None:
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "city": "杭州"},
                {"id": "B0POI002", "name": "灵隐寺", "city": "杭州"},
            ]
        },
        fetched_at=datetime(2026, 12, 15, 11, 30, tzinfo=UTC),
    )
    poi_tool = _poi_tool(envelope)
    poi_detail_tool = _empty_tool(
        "get-poi-detail",
        Capability.POI_DETAIL,
        {"poi_id": {"type": "string"}},
        ["poi_id"],
    )
    nearby_tool = _empty_tool(
        "search-nearby",
        Capability.NEARBY,
        {
            "keyword": {"type": "string"},
            "location": {"type": "string"},
            "radius": {"type": "integer"},
        },
        ["keyword", "location"],
    )
    distance_tool = _empty_tool(
        "measure-distance",
        Capability.DISTANCE,
        {"origin": {"type": "object"}, "destination": {"type": "object"}},
        ["origin", "destination"],
    )
    nav_tool = _empty_tool(
        "create-nav-link",
        Capability.NAV_LINK,
        {"lon": {"type": "number"}, "lat": {"type": "number"}},
        ["lon", "lat"],
    )
    taxi_tool = _empty_tool(
        "create-taxi-link",
        Capability.TAXI_LINK,
        {
            "slon": {"type": "number"},
            "slat": {"type": "number"},
            "sname": {"type": "string"},
            "dlon": {"type": "number"},
            "dlat": {"type": "number"},
            "dname": {"type": "string"},
        },
        ["dlon", "dlat", "dname"],
    )
    personal_map_tool = _empty_tool(
        "create-personal-map",
        Capability.PERSONAL_MAP,
        {"org_name": {"type": "string"}, "line_list": {"type": "array"}},
        ["org_name", "line_list"],
    )
    gateway = _gateway(
        poi_tool,
        poi_detail_tool,
        nearby_tool,
        distance_tool,
        nav_tool,
        taxi_tool,
        personal_map_tool,
    )
    task = _stage2_task(
        [
            Capability.POI,
            Capability.POI_DETAIL,
            Capability.NEARBY,
            Capability.DISTANCE,
            Capability.NAV_LINK,
            Capability.TAXI_LINK,
            Capability.PERSONAL_MAP,
        ],
        tool_budget=20,
    )

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.PARTIAL
    assert poi_detail_tool.call_count == 2
    assert Capability.POI_DETAIL not in result.failed_capabilities
    for capability in (
        Capability.NEARBY,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    ):
        assert capability in result.failed_capabilities
        assert any(
            "缺少坐标" in warning and capability.name in warning
            for warning in result.warnings
        )
    for tool in (nearby_tool, distance_tool, nav_tool, taxi_tool, personal_map_tool):
        assert tool.call_count == 0


async def test_research_second_phase_records_failure_for_missing_tool() -> None:
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                }
            ]
        },
        fetched_at=datetime(2026, 12, 15, 11, 45, tzinfo=UTC),
    )
    gateway = _gateway(_poi_tool(envelope))
    task = _stage2_task([Capability.POI, Capability.DISTANCE])

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.PARTIAL
    assert Capability.DISTANCE in result.failed_capabilities
    assert any(
        "没有已注册的只读工具" in warning and "distance" in warning
        for warning in result.warnings
    )


async def test_research_second_phase_respects_budget_for_new_capabilities() -> None:
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                },
                {
                    "id": "B0POI002",
                    "name": "灵隐寺",
                    "location": "120.13,30.24",
                },
            ]
        },
        fetched_at=datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
    )
    poi_tool = _poi_tool(envelope)
    poi_detail_tool = _empty_tool(
        "get-poi-detail",
        Capability.POI_DETAIL,
        {"poi_id": {"type": "string"}},
        ["poi_id"],
    )
    nav_tool = _empty_tool(
        "create-nav-link",
        Capability.NAV_LINK,
        {"lon": {"type": "number"}, "lat": {"type": "number"}},
        ["lon", "lat"],
    )
    gateway = _gateway(poi_tool, poi_detail_tool, nav_tool)
    task = _stage2_task(
        [Capability.POI, Capability.POI_DETAIL, Capability.NAV_LINK],
        tool_budget=3,
    )

    result = await ResearchAgent(gateway).run(task)

    assert poi_tool.call_count == 1
    assert poi_detail_tool.call_count == 2
    assert nav_tool.call_count == 0
    assert any(
        "第二阶段查询共 2 次调用，已按剩余工具预算裁剪为 0 次" in warning
        for warning in result.warnings
    )


async def test_research_poi_detail_backfills_coordinates_before_dependent_calls() -> None:
    fetched_at = datetime(2026, 12, 15, 13, 0, tzinfo=UTC)
    events: list[tuple[str, dict[str, Any]]] = []
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "city": "杭州"},
                {"id": "B0POI002", "name": "灵隐寺", "city": "杭州"},
            ]
        },
        fetched_at=fetched_at,
    )
    detail_locations = {
        "B0POI001": ("西湖", "120.15,30.28", "浙江省杭州市西湖区西湖"),
        "B0POI002": ("灵隐寺", "120.13,30.24", "浙江省杭州市西湖区灵隐寺"),
    }

    def recording(name: str, payload: Any) -> Any:
        def _respond(params: dict[str, Any], context: ToolContext) -> Any:
            del context
            events.append((name, dict(params)))
            return payload

        return _respond

    def poi_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        events.append(("search-pois", dict(params)))
        return envelope.model_dump(mode="json")

    def detail_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        events.append(("get-poi-detail", dict(params)))
        poi_id = params["poi_id"]
        name, location, address = detail_locations[poi_id]
        return normalize_mcp_result(
            {
                "pois": [
                    {
                        "id": poi_id,
                        "name": name,
                        "address": address,
                        "location": location,
                        "city": "杭州",
                    }
                ]
            },
            provider="amap",
            capability=Capability.POI_DETAIL,
            query=poi_id,
            fetched_at=fetched_at,
            ttl=3600,
            status=EvidenceStatus.LIVE,
        ).model_dump(mode="json")

    poi_tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=poi_response,
        max_retries=0,
    )
    poi_detail_tool = make_fake_tool(
        name="get-poi-detail",
        capability=Capability.POI_DETAIL,
        properties={"poi_id": {"type": "string"}},
        required=["poi_id"],
        default_response=detail_response,
        max_retries=0,
    )
    nearby_tool = make_fake_tool(
        name="search-nearby",
        capability=Capability.NEARBY,
        properties={
            "keyword": {"type": "string"},
            "location": {"type": "string"},
            "radius": {"type": "integer"},
            "strategy": {"type": "integer"},
        },
        required=["keyword", "location"],
        default_response=recording(
            "search-nearby",
            [{"id": "nearby-1", "name": "浙江省博物馆", "city": "杭州"}],
        ),
        max_retries=0,
    )
    distance_tool = make_fake_tool(
        name="measure-distance",
        capability=Capability.DISTANCE,
        properties={
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string"},
        },
        required=["origin", "destination"],
        default_response=recording(
            "measure-distance",
            [{"distance": 1200, "duration": 300, "mode": "straight"}],
        ),
        max_retries=0,
    )
    nav_tool = make_fake_tool(
        name="create-nav-link",
        capability=Capability.NAV_LINK,
        properties={"lon": {"type": "number"}, "lat": {"type": "number"}},
        required=["lon", "lat"],
        default_response=recording(
            "create-nav-link",
            [
                {
                    "title": "高德导航",
                    "action_url": "amapuri://navi?sourceApplication=travel-agent&lat=30.28&lon=120.15",
                }
            ],
        ),
        max_retries=0,
    )
    taxi_tool = make_fake_tool(
        name="create-taxi-link",
        capability=Capability.TAXI_LINK,
        properties={
            "slon": {"type": "number"},
            "slat": {"type": "number"},
            "sname": {"type": "string"},
            "dlon": {"type": "number"},
            "dlat": {"type": "number"},
            "dname": {"type": "string"},
        },
        required=["dlon", "dlat", "dname"],
        default_response=recording(
            "create-taxi-link",
            [
                {
                    "title": "高德打车",
                    "action_url": "amapuri://drive/taketaxi?sourceApplication=travel-agent",
                }
            ],
        ),
        max_retries=0,
    )
    personal_map_tool = make_fake_tool(
        name="create-personal-map",
        capability=Capability.PERSONAL_MAP,
        properties={"org_name": {"type": "string"}, "line_list": {"type": "array"}},
        required=["org_name", "line_list"],
        default_response=recording(
            "create-personal-map",
            [
                {
                    "title": "个人地图",
                    "action_url": (
                        "amapuri://workinamap/createwithtoken"
                        "?sourceApplication=travel-agent"
                    ),
                }
            ],
        ),
        max_retries=0,
    )
    route_point_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "lng": {"type": "number"},
            "lat": {"type": "number"},
        },
        "additionalProperties": False,
    }
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": route_point_schema,
            "destination": route_point_schema,
            "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
        },
        required=["origin", "destination", "mode"],
        default_response=recording(
            "search-route",
            [{"id": "route-1", "name": "西湖→灵隐寺", "price": 0, "city": "杭州"}],
        ),
        max_retries=0,
    )
    gateway = _gateway(
        poi_tool,
        poi_detail_tool,
        nearby_tool,
        distance_tool,
        nav_tool,
        taxi_tool,
        personal_map_tool,
        route_tool,
    )
    task = _stage2_task(
        [
            Capability.POI,
            Capability.POI_DETAIL,
            Capability.ROUTE,
            Capability.DISTANCE,
            Capability.NEARBY,
            Capability.NAV_LINK,
            Capability.TAXI_LINK,
            Capability.PERSONAL_MAP,
        ],
        interests=["博物馆"],
        tool_budget=20,
    )

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.SUCCESS
    assert result.failed_capabilities == []
    assert events[0][0] == "search-pois"
    assert [name for name, _ in events[1:3]] == ["get-poi-detail", "get-poi-detail"]
    assert {params["poi_id"] for _, params in events[1:3]} == {"B0POI001", "B0POI002"}
    dependent_names = {name for name, _ in events[3:]}
    assert dependent_names == {
        "search-route",
        "measure-distance",
        "search-nearby",
        "create-nav-link",
        "create-taxi-link",
        "create-personal-map",
    }

    assert nearby_tool.calls[0][0] == {
        "keyword": "博物馆",
        "location": "120.15,30.28",
        "radius": 2000,
    }
    assert distance_tool.calls[0][0] == {
        "origin": {"name": "西湖", "lng": 120.15, "lat": 30.28},
        "destination": {"name": "灵隐寺", "lng": 120.13, "lat": 30.24},
        "mode": "straight",
    }
    assert [params for params, _ in nav_tool.calls] == [
        {"lon": 120.15, "lat": 30.28},
        {"lon": 120.13, "lat": 30.24},
    ]
    assert taxi_tool.calls[0][0] == {
        "slon": 120.15,
        "slat": 30.28,
        "sname": "西湖",
        "dlon": 120.13,
        "dlat": 30.24,
        "dname": "灵隐寺",
    }
    assert personal_map_tool.calls[0][0] == {
        "org_name": "杭州行程点位",
        "line_list": [
            {
                "title": "推荐点位",
                "pointInfoList": [
                    {"name": "西湖", "lon": 120.15, "lat": 30.28, "poiId": "B0POI001"},
                    {"name": "灵隐寺", "lon": 120.13, "lat": 30.24, "poiId": "B0POI002"},
                ],
            }
        ],
    }
    assert route_tool.calls[0][0]["origin"] == {
        "name": "西湖",
        "lng": 120.15,
        "lat": 30.28,
    }
    assert route_tool.calls[0][0]["destination"] == {
        "name": "灵隐寺",
        "lng": 120.13,
        "lat": 30.24,
    }
    evidence_capabilities = {item.capability for item in result.evidence}
    for capability in (
        Capability.POI_DETAIL,
        Capability.ROUTE,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
        Capability.NEARBY,
    ):
        assert capability in evidence_capabilities
    hydrated = {
        candidate.external_id: candidate
        for candidate in result.candidates
        if candidate.external_id in {"B0POI001", "B0POI002"}
    }
    assert hydrated["B0POI001"].data["location"] == "120.15,30.28"
    assert hydrated["B0POI001"].data["address"] == "浙江省杭州市西湖区西湖"
    assert hydrated["B0POI002"].data["location"] == "120.13,30.24"


async def test_research_poi_detail_evidence_only_backfills_coordinates() -> None:
    fetched_at = datetime(2026, 12, 15, 13, 10, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "city": "杭州"},
                {"id": "B0POI002", "name": "灵隐寺", "city": "杭州"},
            ]
        },
        fetched_at=fetched_at,
    )

    def detail_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        poi_id = params["poi_id"]
        payload = {
            "pois": [
                {
                    "id": poi_id,
                    "address": "浙江省杭州市西湖区",
                    "location": "120.15,30.28" if poi_id == "B0POI001" else "120.13,30.24",
                    "city": "杭州",
                }
            ]
        }
        return normalize_mcp_result(
            payload,
            provider="amap",
            capability=Capability.POI_DETAIL,
            query=poi_id,
            fetched_at=fetched_at,
            ttl=3600,
            status=EvidenceStatus.LIVE,
        ).model_dump(mode="json")

    poi_tool = _poi_tool(envelope)
    poi_detail_tool = make_fake_tool(
        name="get-poi-detail",
        capability=Capability.POI_DETAIL,
        properties={"poi_id": {"type": "string"}},
        required=["poi_id"],
        default_response=detail_response,
        max_retries=0,
    )
    route_tool = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string"},
        },
        required=["origin", "destination", "mode"],
        default_response=[{"id": "route-1", "name": "西湖→灵隐寺", "price": 0}],
        max_retries=0,
    )
    gateway = _gateway(poi_tool, poi_detail_tool, route_tool)
    task = _stage2_task(
        [Capability.POI, Capability.POI_DETAIL, Capability.ROUTE],
        tool_budget=10,
    )

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.SUCCESS
    assert route_tool.call_count == 1
    assert route_tool.calls[0][0]["origin"] == {
        "name": "西湖",
        "lng": 120.15,
        "lat": 30.28,
    }
    assert route_tool.calls[0][0]["destination"] == {
        "name": "灵隐寺",
        "lng": 120.13,
        "lat": 30.24,
    }
    hydrated = [
        candidate
        for candidate in result.candidates
        if candidate.external_id == "B0POI001"
    ]
    assert hydrated
    assert hydrated[0].data["location"] == "120.15,30.28"
    assert hydrated[0].data["address"] == "浙江省杭州市西湖区"


async def test_research_poi_detail_and_second_phase_share_remaining_budget() -> None:
    fetched_at = datetime(2026, 12, 15, 13, 20, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {"id": "B0POI001", "name": "西湖", "city": "杭州"},
                {"id": "B0POI002", "name": "灵隐寺", "city": "杭州"},
            ]
        },
        fetched_at=fetched_at,
    )

    def detail_response(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        poi_id = params["poi_id"]
        return normalize_mcp_result(
            {
                "pois": [
                    {
                        "id": poi_id,
                        "name": "西湖" if poi_id == "B0POI001" else "灵隐寺",
                        "address": "浙江省杭州市西湖区",
                        "location": "120.15,30.28",
                        "city": "杭州",
                    }
                ]
            },
            provider="amap",
            capability=Capability.POI_DETAIL,
            query=poi_id,
            fetched_at=fetched_at,
            ttl=3600,
            status=EvidenceStatus.LIVE,
        ).model_dump(mode="json")

    poi_tool = _poi_tool(envelope)
    poi_detail_tool = make_fake_tool(
        name="get-poi-detail",
        capability=Capability.POI_DETAIL,
        properties={"poi_id": {"type": "string"}},
        required=["poi_id"],
        default_response=detail_response,
        max_retries=0,
    )
    nav_tool = _empty_tool(
        "create-nav-link",
        Capability.NAV_LINK,
        {"lon": {"type": "number"}, "lat": {"type": "number"}},
        ["lon", "lat"],
    )
    gateway = _gateway(poi_tool, poi_detail_tool, nav_tool)
    task = _stage2_task(
        [Capability.POI, Capability.POI_DETAIL, Capability.NAV_LINK],
        tool_budget=2,
    )

    result = await ResearchAgent(gateway).run(task)

    assert poi_tool.call_count == 1
    assert poi_detail_tool.call_count == 1
    assert nav_tool.call_count == 0
    assert (
        poi_tool.call_count + poi_detail_tool.call_count + nav_tool.call_count
        == task.tool_budget
    )
    assert any(
        "POI 详情查询共 2 次调用，已按剩余工具预算裁剪为 1 次" in warning
        for warning in result.warnings
    )
    assert any(
        "第二阶段查询共 1 次调用，已按剩余工具预算裁剪为 0 次" in warning
        for warning in result.warnings
    )


def test_research_legacy_normalizer_new_capability_candidate_rules() -> None:
    agent = ResearchAgent(ToolGateway(ToolRegistry(), max_retries=0))
    non_candidate_ttls = {
        Capability.GEOCODE: 86400,
        Capability.REVERSE_GEOCODE: 86400,
        Capability.DISTANCE: 600,
        Capability.NAV_LINK: 600,
        Capability.TAXI_LINK: 600,
        Capability.PERSONAL_MAP: 600,
    }
    for capability, expected_ttl in non_candidate_ttls.items():
        call = _PlannedCall(
            capability=capability,
            tool_name=f"fake-{capability.value}",
            params={},
        )
        evidence, candidates = agent._normalize_legacy_result(
            call,
            [{"id": "item-1", "name": "示例", "action_url": "https://example.com/a"}],
            False,
            "query",
        )
        assert len(evidence) == 1
        assert evidence[0].capability is capability
        assert evidence[0].ttl == expected_ttl
        assert candidates == []

    for capability in (Capability.POI_DETAIL, Capability.NEARBY):
        call = _PlannedCall(
            capability=capability,
            tool_name=f"fake-{capability.value}",
            params={},
        )
        evidence, candidates = agent._normalize_legacy_result(
            call,
            [{"id": "poi-1", "name": "西湖", "address": "杭州"}],
            False,
            "query",
        )
        assert len(evidence) == 1
        assert evidence[0].ttl == 3600
        assert len(candidates) == 1
        assert candidates[0].category is CandidateType.ATTRACTION
        assert candidates[0].external_id == "poi-1"
        assert candidates[0].name == "西湖"


@pytest.mark.parametrize(
    ("payload", "expected_data"),
    [
        (
            {
                "title": "导航",
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "meta": {"source": "amap"},
            },
            {
                "title": "导航",
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "meta": {"source": "amap"},
            },
        ),
        (
            [
                {
                    "name": "西湖",
                    "url": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                }
            ],
            {
                "name": "西湖",
                "url": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
            },
        ),
        (
            {
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "results": [{"name": "西湖"}],
            },
            {"name": "西湖"},
        ),
        (
            "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
            {"value": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15"},
        ),
    ],
)
async def test_research_legacy_extracts_amap_deeplink(
    payload: Any,
    expected_data: dict[str, Any],
) -> None:
    expected_url = "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15"
    tool = make_fake_tool(
        name="geocode-address",
        capability=Capability.GEOCODE,
        properties={"address": {"type": "string"}, "city": {"type": "string"}},
        required=["address"],
        default_response=payload,
        max_retries=0,
    )
    agent = ResearchAgent(_gateway(tool))

    result = await agent.run(_stage2_task([Capability.GEOCODE]))

    assert result.status is ResearchStatus.SUCCESS
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.action_url == expected_url
    assert evidence.link_type is LinkType.MAP
    assert evidence.data == expected_data
    assert result.candidates == []
