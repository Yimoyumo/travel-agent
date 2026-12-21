"""Regression tests for schemas observed from the configured real MCP servers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from travel_agent.domain.enums import Capability
from travel_agent.tools.mcp_adapter import (
    MCPToolAdapter,
    check_schema_compatibility,
    map_canonical_params,
)


class FakeMCPTool:
    def __init__(
        self,
        name: str,
        properties: dict[str, Any],
        required: Sequence[str],
        *,
        description: str = "",
        response: Any = None,
    ) -> None:
        self.name = name
        self.description = description
        self.input_schema = {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        }
        self.response = response if response is not None else {"items": []}
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, arguments: dict[str, Any]) -> Any:
        self.calls.append(dict(arguments))
        return self.response


class FakeMCPClient:
    def __init__(self, servers: Mapping[str, Sequence[FakeMCPTool]]) -> None:
        self.connections: dict[str, dict[str, Any]] = {name: {} for name in servers}
        self._servers = {name: list(tools) for name, tools in servers.items()}

    async def get_tools(self, *, server_name: str | None = None) -> list[FakeMCPTool]:
        if server_name is None:
            return [tool for tools in self._servers.values() for tool in tools]
        return list(self._servers.get(server_name, []))


@pytest.mark.asyncio
async def test_12306_ticket_tool_is_bound_as_train_and_maps_city_fields() -> None:
    tool = FakeMCPTool(
        "train.query_train_tickets",
        {
            "from_city": {"type": "string"},
            "to_city": {"type": "string"},
            "date": {"type": "string"},
        },
        ["from_city", "to_city"],
        description="查询中国大陆12306火车票余票信息",
        response={"trains": [{"train_no": "G7301", "price": 73}]},
    )
    adapter = MCPToolAdapter(FakeMCPClient({"train": [tool]}))

    discovery = await adapter.discover()
    bindings = discovery.bindings[Capability.TRAIN]
    assert [binding.tool_name for binding in bindings] == ["train.query_train_tickets"]
    assert Capability.TICKET not in discovery.bindings

    result = await adapter.execute(
        Capability.TRAIN,
        {"origin": "上海", "destination": "杭州", "date": "2026-12-20"},
    )
    assert tool.calls == [
        {"from_city": "上海", "to_city": "杭州", "date": "2026-12-20"}
    ]
    assert result["candidates"][0]["external_id"] == "G7301"


def test_fliggy_train_maps_dep_date_alias() -> None:
    schema = {
        "type": "object",
        "properties": {
            "origin": {"type": "string"},
            "destination": {"type": "string"},
            "dep_date": {"type": "string"},
        },
        "required": ["origin"],
        "additionalProperties": False,
    }
    assert map_canonical_params(
        Capability.TRAIN,
        {"origin": "上海", "destination": "杭州", "date": "2026-12-20"},
        schema,
    ) == {"origin": "上海", "destination": "杭州", "dep_date": "2026-12-20"}


@pytest.mark.asyncio
async def test_amap_transit_maps_required_origin_and_destination_cities() -> None:
    tool = FakeMCPTool(
        "maps_direction_transit_integrated",
        {
            "origin": {"type": "string"},
            "destination": {"type": "string"},
            "city": {"type": "string"},
            "cityd": {"type": "string"},
        },
        ["origin", "destination", "city", "cityd"],
        description="Amap public transit route",
        response={"routes": []},
    )
    adapter = MCPToolAdapter(FakeMCPClient({"amap": [tool]}))

    discovery = await adapter.discover()
    assert discovery.bindings[Capability.ROUTE][0].modes == ("bus",)
    await adapter.execute(
        Capability.ROUTE,
        {
            "origin": {"name": "西湖", "lng": 120.15, "lat": 30.28},
            "destination": {"name": "灵隐寺", "lng": 120.13, "lat": 30.24},
            "origin_city": "杭州",
            "destination_city": "杭州",
            "mode": "bus",
        },
    )
    assert tool.calls == [
        {
            "origin": "120.15,30.28",
            "destination": "120.13,30.24",
            "city": "杭州",
            "cityd": "杭州",
        }
    ]


@pytest.mark.asyncio
async def test_trip_attraction_discovery_is_poi_not_ticket() -> None:
    tool = FakeMCPTool(
        "search_attractions",
        {
            "city": {"type": "string"},
            "days": {"type": "integer"},
            "interests": {"type": "array"},
        },
        ["city"],
        description="Trip.com attraction discovery",
        response={"attractions": [{"name": "西湖", "city": "杭州"}]},
    )
    adapter = MCPToolAdapter(FakeMCPClient({"trip": [tool]}))

    discovery = await adapter.discover()
    assert [binding.tool_name for binding in discovery.bindings[Capability.POI]] == [
        "search_attractions"
    ]
    assert Capability.TICKET not in discovery.bindings


@pytest.mark.asyncio
async def test_fliggy_hotel_maps_dest_name_and_stay_dates() -> None:
    tool = FakeMCPTool(
        "search_hotel",
        {
            "dest_name": {"type": "string"},
            "check_in_date": {"type": "string"},
            "check_out_date": {"type": "string"},
        },
        ["dest_name"],
        description="Fliggy hotel search",
        response={"hotels": [{"id": "hotel-1", "name": "西湖酒店", "price": 400}]},
    )
    adapter = MCPToolAdapter(FakeMCPClient({"fliggy": [tool]}))

    discovery = await adapter.discover()
    assert [binding.tool_name for binding in discovery.bindings[Capability.HOTEL]] == [
        "search_hotel"
    ]
    result = await adapter.execute(
        Capability.HOTEL,
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
        },
    )
    assert tool.calls == [
        {
            "dest_name": "杭州",
            "check_in_date": "2026-12-20",
            "check_out_date": "2026-12-22",
        }
    ]
    assert result["candidates"][0]["external_id"] == "hotel-1"


@pytest.mark.asyncio
async def test_fliggy_hotel_supports_full_filter_params() -> None:
    tool = FakeMCPTool(
        "search_hotel",
        {
            "dest_name": {"type": "string"},
            "key_words": {"type": "string"},
            "poi_name": {"type": "string"},
            "hotel_types": {"type": "string"},
            "hotel_bed_types": {"type": "string"},
            "hotel_stars": {"type": "string"},
            "sort": {"type": "string"},
            "max_price": {"type": "integer"},
            "check_in_date": {"type": "string"},
            "check_out_date": {"type": "string"},
        },
        ["dest_name"],
        description="Fliggy hotel search",
        response={"hotels": [{"id": "hotel-1", "name": "西湖酒店", "price": 400}]},
    )
    adapter = MCPToolAdapter(FakeMCPClient({"fliggy": [tool]}))
    await adapter.discover()

    result = await adapter.execute(
        Capability.HOTEL,
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
            "key_words": "西湖",
            "poi_name": "西湖景区",
            "hotel_types": "酒店",
            "hotel_bed_types": "大床房,双床房",
            "hotel_stars": "4,5",
            "sort": "price_asc",
            "max_price": 500,
        },
    )

    assert tool.calls == [
        {
            "dest_name": "杭州",
            "check_in_date": "2026-12-20",
            "check_out_date": "2026-12-22",
            "key_words": "西湖",
            "poi_name": "西湖景区",
            "hotel_types": "酒店",
            "hotel_bed_types": "大床房,双床房",
            "hotel_stars": "4,5",
            "sort": "price_asc",
            "max_price": 500,
        }
    ]
    assert "hotel_bed_types=大床房,双床房" in result["query"]
    assert "guests" not in tool.calls[0]


def _amap_schema(
    properties: dict[str, Any],
    required: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _point_properties() -> dict[str, Any]:
    return {
        "title": {"type": "string"},
        "pointInfoList": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "lon": {"type": "number"},
                    "lat": {"type": "number"},
                    "poiId": {"type": "string"},
                },
                "required": ["name", "lon", "lat", "poiId"],
            },
        },
    }


def _assert_compatible(capability: Capability, schema: dict[str, Any]) -> None:
    compatibility = check_schema_compatibility(capability, schema)
    assert compatibility.compatible is True
    assert compatibility.errors == []


def test_amap_geo_real_schema_is_compatible_and_maps_city() -> None:
    schema = _amap_schema(
        {"address": {"type": "string"}, "city": {"type": "string"}},
        ["address"],
    )
    _assert_compatible(Capability.GEOCODE, schema)
    assert map_canonical_params(
        Capability.GEOCODE,
        {"address": "杭州市西湖区断桥残雪", "city": "杭州"},
        schema,
    ) == {"address": "杭州市西湖区断桥残雪", "city": "杭州"}


def test_amap_regeocode_real_schema_maps_location() -> None:
    schema = _amap_schema({"location": {"type": "string"}}, ["location"])
    _assert_compatible(Capability.REVERSE_GEOCODE, schema)
    assert map_canonical_params(
        Capability.REVERSE_GEOCODE,
        {"location": "120.15,30.28"},
        schema,
    ) == {"location": "120.15,30.28"}


def test_amap_search_detail_real_schema_maps_poi_id_to_id() -> None:
    schema = _amap_schema({"id": {"type": "string"}}, ["id"])
    _assert_compatible(Capability.POI_DETAIL, schema)
    compatibility = check_schema_compatibility(Capability.POI_DETAIL, schema)
    assert compatibility.property_map["poi_id"] == "id"
    assert map_canonical_params(
        Capability.POI_DETAIL,
        {"poi_id": "B0FFH3ABCD"},
        schema,
    ) == {"id": "B0FFH3ABCD"}


def test_amap_around_search_real_schema_maps_keyword_and_stringifies_radius() -> None:
    schema = _amap_schema(
        {
            "keywords": {"type": "string"},
            "location": {"type": "string"},
            "radius": {"type": "string"},
            "strategy": {"type": "integer"},
        },
        ["keywords", "location"],
    )
    _assert_compatible(Capability.NEARBY, schema)
    compatibility = check_schema_compatibility(Capability.NEARBY, schema)
    assert compatibility.property_map["keyword"] == "keywords"
    assert map_canonical_params(
        Capability.NEARBY,
        {
            "keyword": "美食",
            "location": "120.15,30.28",
            "radius": 1000,
            "strategy": 1,
        },
        schema,
    ) == {
        "keywords": "美食",
        "location": "120.15,30.28",
        "radius": "1000",
        "strategy": 1,
    }


def test_amap_distance_real_schema_maps_points_and_modes() -> None:
    schema = _amap_schema(
        {
            "origins": {"type": "string"},
            "destination": {"type": "string"},
            "type": {"type": "string"},
        },
        ["origins", "destination"],
    )
    _assert_compatible(Capability.DISTANCE, schema)
    compatibility = check_schema_compatibility(Capability.DISTANCE, schema)
    assert compatibility.property_map["origin"] == "origins"
    assert compatibility.property_map["mode"] == "type"
    assert map_canonical_params(
        Capability.DISTANCE,
        {
            "origin": {"name": "西湖", "lng": 120.15, "lat": 30.28},
            "destination": {"lng": 120.13, "lat": 30.24},
            "mode": "driving",
        },
        schema,
    ) == {
        "origins": "120.15,30.28",
        "destination": "120.13,30.24",
        "type": "1",
    }
    assert map_canonical_params(
        Capability.DISTANCE,
        {
            "origin": "120.15,30.28|120.16,30.29",
            "destination": "120.13,30.24",
        },
        schema,
    ) == {
        "origins": "120.15,30.28|120.16,30.29",
        "destination": "120.13,30.24",
        "type": "0",
    }
    assert map_canonical_params(
        Capability.DISTANCE,
        {
            "origin": "120.15,30.28",
            "destination": "120.13,30.24",
            "mode": "walking",
        },
        schema,
    )["type"] == "3"


def test_amap_navi_real_schema_stringifies_coordinates() -> None:
    schema = _amap_schema(
        {"lon": {"type": "string"}, "lat": {"type": "string"}},
        ["lon", "lat"],
    )
    _assert_compatible(Capability.NAV_LINK, schema)
    assert map_canonical_params(
        Capability.NAV_LINK,
        {"lon": 120.15, "lat": "30.28"},
        schema,
    ) == {"lon": "120.15", "lat": "30.28"}


def test_amap_taxi_real_schema_requires_destination_and_maps_flat_fields() -> None:
    schema = _amap_schema(
        {
            "slon": {"type": "string"},
            "slat": {"type": "string"},
            "sname": {"type": "string"},
            "dlon": {"type": "string"},
            "dlat": {"type": "string"},
            "dname": {"type": "string"},
        },
        ["dlon", "dlat", "dname"],
    )
    _assert_compatible(Capability.TAXI_LINK, schema)
    assert map_canonical_params(
        Capability.TAXI_LINK,
        {
            "slon": 120.15,
            "slat": 30.28,
            "sname": "西湖",
            "dlon": 120.13,
            "dlat": 30.24,
            "dname": "灵隐寺",
        },
        schema,
    ) == {
        "slon": "120.15",
        "slat": "30.28",
        "sname": "西湖",
        "dlon": "120.13",
        "dlat": "30.24",
        "dname": "灵隐寺",
    }


def test_amap_personal_map_real_schema_maps_snake_case_and_accepts_camel_aliases() -> None:
    schema = _amap_schema(
        {
            "orgName": {"type": "string"},
            "lineList": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": _point_properties(),
                    "required": ["title", "pointInfoList"],
                },
            },
        },
        ["orgName", "lineList"],
    )
    _assert_compatible(Capability.PERSONAL_MAP, schema)
    compatibility = check_schema_compatibility(Capability.PERSONAL_MAP, schema)
    assert compatibility.property_map["org_name"] == "orgName"
    assert compatibility.property_map["line_list"] == "lineList"
    line_list = [
        {
            "title": "第一天",
            "pointInfoList": [
                {"name": "西湖", "lon": 120.15, "lat": 30.28, "poiId": "B0FF0001"}
            ],
        }
    ]
    expected = {"orgName": "杭州两日游", "lineList": line_list}
    assert map_canonical_params(
        Capability.PERSONAL_MAP,
        {"org_name": "杭州两日游", "line_list": line_list},
        schema,
    ) == expected
    assert map_canonical_params(
        Capability.PERSONAL_MAP,
        {"orgName": "杭州两日游", "lineList": line_list},
        schema,
    ) == expected


@pytest.mark.asyncio
async def test_amap_15_real_tools_infer_correct_capabilities_and_bindings() -> None:
    tools = [
        FakeMCPTool(
            "maps_geo",
            {"address": {"type": "string"}, "city": {"type": "string"}},
            ["address"],
            description="地理编码",
        ),
        FakeMCPTool(
            "maps_regeocode",
            {"location": {"type": "string"}},
            ["location"],
            description="逆地理编码",
        ),
        FakeMCPTool(
            "maps_search_detail",
            {"id": {"type": "string"}},
            ["id"],
            description="查询地标详情",
        ),
        FakeMCPTool(
            "maps_around_search",
            {
                "keywords": {"type": "string"},
                "location": {"type": "string"},
                "radius": {"type": "string"},
                "strategy": {"type": "integer"},
            },
            ["keywords", "location"],
            description="周边搜索",
        ),
        FakeMCPTool(
            "maps_distance",
            {
                "origins": {"type": "string"},
                "destination": {"type": "string"},
                "type": {"type": "string"},
            },
            ["origins", "destination"],
            description="距离测量",
        ),
        FakeMCPTool(
            "maps_schema_navi",
            {"lon": {"type": "string"}, "lat": {"type": "string"}},
            ["lon", "lat"],
            description="导航唤端",
        ),
        FakeMCPTool(
            "maps_schema_take_taxi",
            {
                "slon": {"type": "string"},
                "slat": {"type": "string"},
                "sname": {"type": "string"},
                "dlon": {"type": "string"},
                "dlat": {"type": "string"},
                "dname": {"type": "string"},
            },
            ["dlon", "dlat", "dname"],
            description="打车唤端",
        ),
        FakeMCPTool(
            "maps_schema_personal_map",
            {
                "orgName": {"type": "string"},
                "lineList": {"type": "array"},
            },
            ["orgName", "lineList"],
            description="个性化地图唤端",
        ),
        FakeMCPTool(
            "maps_weather",
            {"city": {"type": "string"}},
            ["city"],
            description="天气查询",
        ),
        FakeMCPTool(
            "maps_direction_driving",
            {"origin": {"type": "string"}, "destination": {"type": "string"}},
            ["origin", "destination"],
            description="驾车路径规划",
        ),
        FakeMCPTool(
            "maps_direction_walking",
            {"origin": {"type": "string"}, "destination": {"type": "string"}},
            ["origin", "destination"],
            description="步行路径规划",
        ),
        FakeMCPTool(
            "maps_text_search",
            {"city": {"type": "string"}, "query": {"type": "string"}},
            ["city", "query"],
            description="关键词搜索",
        ),
    ]
    adapter = MCPToolAdapter(FakeMCPClient({"amap": tools}))
    discovery = await adapter.discover()
    bound_tools = {
        capability: [binding.tool_name for binding in bindings]
        for capability, bindings in discovery.bindings.items()
        if bindings
    }
    assert bound_tools == {
        Capability.WEATHER: ["maps_weather"],
        Capability.ROUTE: ["maps_direction_driving", "maps_direction_walking"],
        Capability.POI: ["maps_text_search"],
        Capability.GEOCODE: ["maps_geo"],
        Capability.REVERSE_GEOCODE: ["maps_regeocode"],
        Capability.POI_DETAIL: ["maps_search_detail"],
        Capability.NEARBY: ["maps_around_search"],
        Capability.DISTANCE: ["maps_distance"],
        Capability.NAV_LINK: ["maps_schema_navi"],
        Capability.TAXI_LINK: ["maps_schema_take_taxi"],
        Capability.PERSONAL_MAP: ["maps_schema_personal_map"],
    }
