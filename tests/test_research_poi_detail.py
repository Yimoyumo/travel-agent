"""Research POI detail backfill and shared-budget tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from research_helpers import (
    _empty_tool,
    _gateway,
    _poi_envelope,
    _poi_tool,
    _stage2_task,
)

from travel_agent.agents import ResearchAgent
from travel_agent.domain import (
    Capability,
    EvidenceStatus,
    ResearchStatus,
)
from travel_agent.tools import (
    ToolContext,
    make_fake_tool,
)
from travel_agent.tools.normalizers import normalize_mcp_result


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
