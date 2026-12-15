"""ResearchAgent integration tests: MCP envelopes and two-phase queries."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from graph_support import make_complete_request

from travel_agent.agents import PlannerAgent, ResearchAgent
from travel_agent.domain import (
    ApprovalState,
    ApprovalStatus,
    Capability,
    DateRange,
    EvidenceStatus,
    InformationStatus,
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
) -> ResearchTask:
    return ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 24),
        ),
        origin="上海",
        travelers=2,
        required_capabilities=required_capabilities,
        tool_budget=tool_budget,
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
    assert set(complete.research_task.required_capabilities) == {
        Capability.TRAIN,
        Capability.POI,
        Capability.WEATHER,
        Capability.HOTEL,
        Capability.WEB,
        Capability.ROUTE,
        Capability.TICKET,
    }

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
        Capability.ROUTE,
        Capability.TICKET,
    }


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
