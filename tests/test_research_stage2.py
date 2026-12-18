"""Research second-phase capability and budget tests."""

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
    ResearchStatus,
)
from travel_agent.tools import (
    ToolContext,
    make_fake_tool,
)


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


async def test_research_plans_hotel_search_with_top_attraction_name() -> None:
    fetched_at = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
    envelope = _poi_envelope(
        {
            "pois": [
                {
                    "id": "B0POI001",
                    "name": "西湖",
                    "location": "120.15,30.28",
                    "city": "杭州",
                }
            ]
        },
        fetched_at=fetched_at,
    )
    poi_tool = _poi_tool(envelope)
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
        required=["city", "check_in", "check_out"],
        default_response={
            "hotels": [
                {
                    "hotel_id": "H1",
                    "hotel_name": "西湖酒店",
                    "price": 180,
                    "city": "杭州",
                    "longitude": "120.15",
                    "latitude": "30.25",
                    "rating": "4.7",
                    "star": "舒适型",
                }
            ]
        },
        max_retries=0,
    )
    task = _stage2_task([Capability.POI, Capability.HOTEL], interests=["自然风光"])
    gateway = _gateway(poi_tool, hotel_tool)

    result = await ResearchAgent(gateway).run(task)

    assert result.status is ResearchStatus.SUCCESS
    assert hotel_tool.call_count == 1
    assert hotel_tool.calls[0][0] == {
        "city": "杭州",
        "check_in": "2026-12-20",
        "check_out": "2026-12-24",
        "guests": 2,
        "poi_name": "西湖",
        "sort": "distance_asc",
    }
    hotel_candidates = [
        candidate for candidate in result.candidates if candidate.category.value == "hotel"
    ]
    assert hotel_candidates and hotel_candidates[0].name == "西湖酒店"
    assert hotel_candidates[0].data["rating"] == "4.7"
