"""Tests for MCP discovery, schema mapping, handlers and fallback behavior."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from langchain_core.tools import ToolException
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools import (
    SideEffectLevel,
    ToolContext,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
)
from travel_agent.tools.mcp_adapter import (
    CANONICAL_TOOL_BY_CAPABILITY,
    MCPToolAdapter,
    canonical_tool_specs,
    check_schema_compatibility,
    classify_mcp_error,
    map_canonical_params,
)

FIXED_NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


class FakeMCPTool:
    """Minimal async LangChain-like MCP tool used for discovery and invocation."""

    def __init__(
        self,
        name: str,
        input_schema: dict[str, Any],
        *,
        description: str = "",
        responses: Sequence[Any] | None = None,
    ) -> None:
        self.name = name
        self.description = description
        self.input_schema = input_schema
        self.responses: list[Any] = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, arguments: dict[str, Any]) -> Any:
        self.calls.append(dict(arguments))
        if not self.responses:
            return {"items": []}
        if len(self.responses) == 1:
            response = self.responses[0]
        else:
            response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeMCPClient:
    """Fake MultiServerMCPClient with per-server tools and failures."""

    def __init__(
        self,
        servers: Mapping[str, Sequence[FakeMCPTool]],
        *,
        failures: Mapping[str, BaseException] | None = None,
    ) -> None:
        self._servers = {name: list(tools) for name, tools in servers.items()}
        self._failures = dict(failures or {})
        self.connections: dict[str, dict[str, Any]] = {
            name: {} for name in [*servers, *(failures or {})]
        }
        self.calls: list[str | None] = []

    async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
        await asyncio.sleep(0)
        self.calls.append(server_name)
        if server_name is not None and server_name in self._failures:
            raise self._failures[server_name]
        if server_name is None:
            return [tool for tools in self._servers.values() for tool in tools]
        return list(self._servers.get(server_name, []))


def _object_schema(properties: dict[str, Any], required: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _build_client() -> FakeMCPClient:
    train_tool = FakeMCPTool(
        "query_trains",
        _object_schema(
            {
                "from_station": {"type": "string"},
                "to_station": {"type": "string"},
                "travel_date": {"type": "string"},
                "seat_type": {"type": "string"},
            },
            ["from_station", "to_station", "travel_date"],
        ),
        description="Query 12306 trains",
        responses=[
            {
                "trains": [
                    {
                        "train_no": "G7331",
                        "from": "上海虹桥",
                        "to": "杭州东",
                        "date": "2026-12-20",
                        "price": 73,
                    }
                ]
            }
        ],
    )
    weather_tool = FakeMCPTool(
        "maps_weather",
        _object_schema(
            {
                "city": {"type": "string"},
                "start_date": {"type": "string"},
                "days": {"type": "integer"},
            },
            ["city"],
        ),
        description="Amap weather",
        responses=[{"forecasts": [{"date": "2026-12-20", "text": "晴"}]}],
    )
    route_tool = FakeMCPTool(
        "maps_direction_driving",
        _object_schema(
            {
                "origin": {"type": "string"},
                "destination": {"type": "string"},
            },
            ["origin", "destination"],
        ),
        description="Amap driving direction",
        responses=[{"routes": [{"distance": 1200, "duration": 900}]}],
    )
    poi_tool = FakeMCPTool(
        "maps_text_search",
        _object_schema(
            {"city": {"type": "string"}, "query": {"type": "string"}},
            ["city", "query"],
        ),
        description="Amap POI search",
        responses=[
            {
                "pois": [
                    {
                        "id": "poi-1",
                        "name": "西湖",
                        "address": "西湖区",
                        "url": "https://www.amap.com/poi/poi-1",
                    }
                ]
            }
        ],
    )
    geo_tool = FakeMCPTool(
        "maps_geo",
        _object_schema(
            {"address": {"type": "string"}, "city": {"type": "string"}},
            ["address"],
        ),
        description="Amap geocode",
        responses=[{"results": [{"location": "120.15,30.28", "formatted_address": "西湖"}]}],
    )
    regeo_tool = FakeMCPTool(
        "maps_regeocode",
        _object_schema({"location": {"type": "string"}}, ["location"]),
        description="Amap reverse geocode",
        responses=[{"results": [{"formatted_address": "杭州市西湖区"}]}],
    )
    poi_detail_tool = FakeMCPTool(
        "maps_search_detail",
        _object_schema({"id": {"type": "string"}}, ["id"]),
        description="Amap POI detail",
        responses=[{"poi": {"id": "poi-1", "name": "西湖"}}],
    )
    nearby_tool = FakeMCPTool(
        "maps_around_search",
        _object_schema(
            {
                "keywords": {"type": "string"},
                "location": {"type": "string"},
                "radius": {"type": "string"},
                "strategy": {"type": "integer"},
            },
            ["keywords", "location"],
        ),
        description="Amap around search",
        responses=[{"pois": [{"id": "poi-2", "name": "楼外楼"}]}],
    )
    distance_tool = FakeMCPTool(
        "maps_distance",
        _object_schema(
            {
                "origins": {"type": "string"},
                "destination": {"type": "string"},
                "type": {"type": "string"},
            },
            ["origins", "destination"],
        ),
        description="Amap distance",
        responses=[{"results": [{"distance": "1200", "duration": "300"}]}],
    )
    navi_tool = FakeMCPTool(
        "maps_schema_navi",
        _object_schema({"lon": {"type": "string"}, "lat": {"type": "string"}}, ["lon", "lat"]),
        description="Amap navigation deeplink",
        responses=[[{"type": "text", "text": "amapuri://navi?lon=120.15&lat=30.28"}]],
    )
    taxi_tool = FakeMCPTool(
        "maps_schema_take_taxi",
        _object_schema(
            {
                "slon": {"type": "string"},
                "slat": {"type": "string"},
                "sname": {"type": "string"},
                "dlon": {"type": "string"},
                "dlat": {"type": "string"},
                "dname": {"type": "string"},
            },
            ["dlon", "dlat", "dname"],
        ),
        description="Amap taxi deeplink",
        responses=[[{"type": "text", "text": "amapuri://drive/takeTaxi?dlon=120.13&dlat=30.24"}]],
    )
    personal_map_tool = FakeMCPTool(
        "maps_schema_personal_map",
        _object_schema(
            {
                "orgName": {"type": "string"},
                "lineList": {"type": "array"},
            },
            ["orgName", "lineList"],
        ),
        description="Amap personal map deeplink",
        responses=[
            [{"type": "text", "text": "amapuri://workInAmap/createWithToken?token=abc"}]
        ],
    )
    tavily_tool = FakeMCPTool(
        "tavily_search",
        _object_schema(
            {"query": {"type": "string"}, "max_results": {"type": "integer"}},
            ["query"],
        ),
        description="Tavily web search",
        responses=[{"results": [{"title": "杭州攻略", "url": "https://tavily.com/r/1"}]}],
    )
    fliggy_hotel = FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Fliggy hotel search",
        responses=[
            {
                "hotels": [
                    {"hotel_id": "fh-1", "hotel_name": "飞猪酒店", "price": 450}
                ]
            }
        ],
    )
    fliggy_ticket = FakeMCPTool(
        "search_tickets",
        _object_schema(
            {
                "poi_id": {"type": "string"},
                "date": {"type": "string"},
                "quantity": {"type": "integer"},
            },
            ["poi_id", "date", "quantity"],
        ),
        description="Fliggy ticket search",
        responses=[{"tickets": [{"ticket_id": "ft-1", "name": "西湖游船票", "price": 55}]}],
    )
    trip_hotel = FakeMCPTool(
        "trip_search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Trip.com hotel search",
        responses=[
            {
                "hotels": [
                    {"hotel_id": "th-1", "hotel_name": "携程酒店", "price": 420}
                ]
            }
        ],
    )
    ignored_flight = FakeMCPTool(
        "search_flights",
        _object_schema({"from": {"type": "string"}, "to": {"type": "string"}}),
        description="Flight search",
    )
    return FakeMCPClient(
        {
            "train": [train_tool],
            "amap": [
                weather_tool,
                route_tool,
                poi_tool,
                geo_tool,
                regeo_tool,
                poi_detail_tool,
                nearby_tool,
                distance_tool,
                navi_tool,
                taxi_tool,
                personal_map_tool,
            ],
            "tavily": [tavily_tool],
            "fliggy": [fliggy_hotel, fliggy_ticket, ignored_flight],
            "trip": [trip_hotel],
        }
    )


async def test_discovery_maps_tools_to_canonical_capabilities() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=list(client.connections))

    discovery = await adapter.discover()

    assert discovery.failed_servers == {}
    for capability in CANONICAL_TOOL_BY_CAPABILITY:
        assert discovery.bindings[capability], f"missing binding for {capability.value}"

    assert discovery.bindings[Capability.TRAIN][0].tool_name == "query_trains"
    assert discovery.bindings[Capability.WEATHER][0].tool_name == "maps_weather"
    assert discovery.bindings[Capability.ROUTE][0].tool_name == "maps_direction_driving"
    assert "driving" in discovery.bindings[Capability.ROUTE][0].modes
    assert discovery.bindings[Capability.POI][0].tool_name == "maps_text_search"
    assert discovery.bindings[Capability.WEB][0].tool_name == "tavily_search"
    assert discovery.bindings[Capability.GEOCODE][0].tool_name == "maps_geo"
    assert discovery.bindings[Capability.REVERSE_GEOCODE][0].tool_name == "maps_regeocode"
    assert discovery.bindings[Capability.POI_DETAIL][0].tool_name == "maps_search_detail"
    assert discovery.bindings[Capability.NEARBY][0].tool_name == "maps_around_search"
    assert discovery.bindings[Capability.DISTANCE][0].tool_name == "maps_distance"
    assert discovery.bindings[Capability.NAV_LINK][0].tool_name == "maps_schema_navi"
    assert discovery.bindings[Capability.TAXI_LINK][0].tool_name == "maps_schema_take_taxi"
    assert discovery.bindings[Capability.PERSONAL_MAP][0].tool_name == "maps_schema_personal_map"

    hotel_bindings = discovery.bindings[Capability.HOTEL]
    assert [binding.provider for binding in hotel_bindings] == ["fliggy", "trip.com"]
    assert hotel_bindings[0].tool_name == "search_hotels"
    assert "search_flights" not in {
        info.name for infos in discovery.tools_by_server.values() for info in infos
        if info.capability is not None
    }


@pytest.mark.asyncio
async def test_parallel_discovery_shares_one_cold_start() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client)

    results = await asyncio.gather(*(adapter.discover() for _ in range(8)))

    assert all(result is results[0] for result in results)
    assert client.calls == ["train", "amap", "tavily", "fliggy", "trip"]


async def test_register_tools_registers_canonical_specs_and_schemas() -> None:
    adapter = MCPToolAdapter(_build_client(), now=lambda: FIXED_NOW)
    registry = ToolRegistry()
    specs = await adapter.register_tools(registry)

    assert set(specs) == set(CANONICAL_TOOL_BY_CAPABILITY.values())
    assert set(registry.names()) == set(specs)

    train_spec = registry.get("search-trains").spec
    assert train_spec.capability is Capability.TRAIN
    assert train_spec.side_effect is SideEffectLevel.READ
    assert train_spec.timeout_seconds == 20.0
    assert train_spec.max_results == 500
    assert train_spec.parameters_schema["required"] == ["origin", "destination", "date"]
    assert train_spec.rate_limit is not None
    assert train_spec.rate_limit.max_calls == 200

    web_spec = registry.get("search-web").spec
    assert web_spec.timeout_seconds == 20.0
    assert web_spec.max_results == 5
    assert web_spec.parameters_schema["properties"]["max_results"]["default"] == 5

    hotel_spec = registry.get("search-hotels").spec
    assert hotel_spec.max_results == 20
    assert hotel_spec.timeout_seconds == 30.0

    for tool_name in (
        "geocode-address",
        "reverse-geocode",
        "get-poi-detail",
        "search-nearby",
        "measure-distance",
        "create-nav-link",
        "create-taxi-link",
        "create-personal-map",
    ):
        spec = registry.get(tool_name).spec
        assert spec.side_effect is SideEffectLevel.READ
        assert spec.max_retries == 1
        assert spec.timeout_seconds in {15.0, 20.0}
        assert spec.max_results is not None and spec.max_results >= 5

    for tool_name in ("create-nav-link", "create-taxi-link", "create-personal-map"):
        assert registry.get(tool_name).spec.cache_ttl_seconds == 0
    assert registry.get("geocode-address").spec.cache_ttl_seconds == 3600
    assert registry.get("search-nearby").spec.cache_ttl_seconds == 3600

    fresh = canonical_tool_specs()
    assert set(fresh) == set(specs)


def test_schema_compatibility_and_parameter_mapping_aliases() -> None:
    schema = _object_schema(
        {
            "from_station": {"type": "string"},
            "to_station": {"type": "string"},
            "travel_date": {"type": "string"},
            "seat_type": {"type": "string"},
        },
        ["from_station", "to_station", "travel_date"],
    )
    compatibility = check_schema_compatibility(Capability.TRAIN, schema)
    assert compatibility.compatible is True
    assert compatibility.errors == []
    assert compatibility.property_map["origin"] == "from_station"
    assert compatibility.property_map["destination"] == "to_station"
    assert compatibility.property_map["date"] == "travel_date"

    mapped = map_canonical_params(
        Capability.TRAIN,
        {
            "origin": "上海虹桥",
            "destination": "杭州东",
            "date": "2026-12-20",
            "seat_type": "二等座",
        },
        schema,
    )
    assert mapped == {
        "from_station": "上海虹桥",
        "to_station": "杭州东",
        "travel_date": "2026-12-20",
        "seat_type": "二等座",
    }


def test_route_objects_are_mapped_to_coordinates_for_string_schema() -> None:
    schema = _object_schema(
        {
            "origin": {"type": "string"},
            "destination": {"type": "string"},
        },
        ["origin", "destination"],
    )
    mapped = map_canonical_params(
        Capability.ROUTE,
        {
            "origin": {"lng": 120.15, "lat": 30.28},
            "destination": {"name": "西湖", "lng": 120.13, "lat": 30.24},
            "mode": "driving",
        },
        schema,
    )
    assert mapped == {"origin": "120.15,30.28", "destination": "120.13,30.24"}

    object_schema = _object_schema(
        {
            "origin": {
                "type": "object",
                "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
            },
            "destination": {
                "type": "object",
                "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
            },
        },
        ["origin", "destination"],
    )
    mapped_objects = map_canonical_params(
        Capability.ROUTE,
        {
            "origin": {"lng": 120.15, "lat": 30.28},
            "destination": {"lng": 120.13, "lat": 30.24},
            "mode": "walk",
        },
        object_schema,
    )
    assert mapped_objects["origin"] == {"lng": 120.15, "lat": 30.28}


def test_incompatible_schema_and_invalid_mapped_params_raise_parameter_errors() -> None:
    incompatible = _object_schema(
        {"secret_token": {"type": "string"}},
        ["secret_token"],
    )
    compatibility = check_schema_compatibility(Capability.POI, incompatible)
    assert compatibility.compatible is False
    assert "secret_token" in compatibility.errors[0]

    with pytest.raises(ToolFailure) as exc_info:
        map_canonical_params(Capability.POI, {"city": "杭州", "keyword": "西湖"}, incompatible)
    assert exc_info.value.error.layer is ErrorLayer.PARAMETER
    assert exc_info.value.error.code == "mcp_schema_incompatible"

    wrong_type = _object_schema(
        {"city": {"type": "string"}, "keyword": {"type": "string"}, "radius": {"type": "string"}},
        ["city", "keyword"],
    )
    with pytest.raises(ToolFailure) as invalid_info:
        map_canonical_params(
            Capability.POI,
            {"city": "杭州", "keyword": "西湖", "radius": 1000},
            wrong_type,
        )
    assert invalid_info.value.error.layer is ErrorLayer.PARAMETER
    assert invalid_info.value.error.code == "mcp_parameter_validation_failed"


async def test_gateway_executes_mcp_tool_with_canonical_params_and_normalizes() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW)
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    result = await gateway.execute(
        "search-pois",
        {"city": "杭州", "keyword": "西湖"},
        ToolContext(trip_id="trip-1", node="research"),
    )

    assert result.success is True
    assert result.error is None
    data = result.data
    assert data["provider"] == "amap"
    assert data["capability"] == "poi"
    assert data["query"] == "杭州 西湖"
    assert data["fetched_at"].startswith("2026-12-15T10:00:00")
    assert data["ttl"] == 3600
    assert data["status"] == "live"
    assert data["raw_hash"].startswith("sha256:")
    assert data["candidates"][0]["name"] == "西湖"
    assert data["evidence"][0]["provider"] == "amap"

    poi_tool = client._servers["amap"][2]
    assert poi_tool.calls == [{"city": "杭州", "query": "西湖"}]


async def test_amap_new_capabilities_execute_with_mapped_params_and_deeplink_evidence() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["amap"])
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    nearby = await gateway.execute(
        "search-nearby",
        {"keyword": "美食", "location": "120.15,30.28", "radius": 1000},
    )
    assert nearby.success is True
    assert nearby.data["candidates"][0]["name"] == "楼外楼"
    nearby_tool = next(
        tool for tool in client._servers["amap"] if tool.name == "maps_around_search"
    )
    assert nearby_tool.calls == [
        {"keywords": "美食", "location": "120.15,30.28", "radius": "1000"}
    ]

    navi = await gateway.execute("create-nav-link", {"lon": 120.15, "lat": 30.28})
    assert navi.success is True
    assert navi.data["action_url"] == "amapuri://navi?lon=120.15&lat=30.28"
    assert navi.data["link_type"] == "map"
    assert navi.data["evidence"][0]["action_url"] == "amapuri://navi?lon=120.15&lat=30.28"
    assert navi.data["candidates"] == []
    navi_tool = next(tool for tool in client._servers["amap"] if tool.name == "maps_schema_navi")
    assert navi_tool.calls == [{"lon": "120.15", "lat": "30.28"}]

    line_list = [
        {
            "title": "第一天",
            "pointInfoList": [
                {"name": "西湖", "lon": 120.15, "lat": 30.28, "poiId": "B0FF0001"}
            ],
        }
    ]
    personal = await gateway.execute(
        "create-personal-map",
        {"orgName": "杭州两日游", "lineList": line_list},
    )
    assert personal.success is True
    assert personal.data["action_url"] == "amapuri://workInAmap/createWithToken?token=abc"
    personal_tool = next(
        tool for tool in client._servers["amap"] if tool.name == "maps_schema_personal_map"
    )
    assert personal_tool.calls == [{"orgName": "杭州两日游", "lineList": line_list}]


async def test_gateway_truncates_mcp_candidates_by_max_results() -> None:
    many_pois = {"pois": [{"id": f"p-{i}", "name": f"景点{i}"} for i in range(25)]}
    poi_tool = FakeMCPTool(
        "maps_text_search",
        _object_schema(
            {"city": {"type": "string"}, "query": {"type": "string"}},
            ["city", "query"],
        ),
        description="Amap POI search",
        responses=[many_pois],
    )
    client = FakeMCPClient({"amap": [poi_tool]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["amap"])
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    result = await gateway.execute("search-pois", {"city": "杭州", "keyword": "景点"})

    assert result.success is True
    assert result.truncated is True
    assert result.original_count == 25
    assert result.returned_count == 20
    assert len(result.data["candidates"]) == 20


async def test_fliggy_failure_falls_back_to_trip_com() -> None:
    fliggy_hotel = FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Fliggy hotel search",
        responses=[ToolException("fliggy service unavailable")],
    )
    trip_hotel = FakeMCPTool(
        "trip_search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Trip.com hotel search",
        responses=[{"hotels": [{"hotel_id": "trip-1", "hotel_name": "Trip 酒店", "price": 400}]}],
    )
    client = FakeMCPClient({"fliggy": [fliggy_hotel], "trip": [trip_hotel]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["fliggy", "trip"])
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    params = {
        "city": "杭州",
        "check_in": "2026-12-20",
        "check_out": "2026-12-22",
        "guests": 2,
    }
    result = await gateway.execute("search-hotels", params)

    assert result.success is True
    assert result.data["provider"] == "trip.com"
    assert result.data["fallback_from"] == "fliggy"
    assert any("fliggy" in warning for warning in result.data["warnings"])
    assert result.data["candidates"][0]["provider"] == "trip.com"
    assert result.data["evidence"][0]["provider"] == "trip.com"
    assert len(fliggy_hotel.calls) == 1
    assert len(trip_hotel.calls) == 1


async def test_all_provider_failures_return_structured_error_with_attempts() -> None:
    fliggy_hotel = FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Fliggy hotel search",
        responses=[RuntimeError("fliggy down")],
    )
    trip_hotel = FakeMCPTool(
        "trip_search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Trip.com hotel search",
        responses=[TimeoutError("trip timed out")],
    )
    client = FakeMCPClient({"fliggy": [fliggy_hotel], "trip": [trip_hotel]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["fliggy", "trip"])
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry, max_retries=0)

    result = await gateway.execute(
        "search-hotels",
        {"city": "杭州", "check_in": "2026-12-20", "check_out": "2026-12-22", "guests": 2},
    )

    assert result.success is False
    assert result.error is not None
    assert result.error.layer is ErrorLayer.EXECUTION
    assert result.error.code == "timeout"
    assert result.error.retryable is True
    attempts = result.error.details["attempts"]
    assert len(attempts) == 2
    assert attempts[0]["provider"] == "fliggy"
    assert attempts[1]["provider"] == "trip.com"


async def test_missing_capability_returns_routing_error() -> None:
    train_tool = FakeMCPTool(
        "query_trains",
        _object_schema(
            {
                "origin": {"type": "string"},
                "destination": {"type": "string"},
                "date": {"type": "string"},
            },
            ["origin", "destination", "date"],
        ),
        description="12306 train search",
    )
    client = FakeMCPClient({"train": [train_tool]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["train"])
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    result = await gateway.execute("search-web", {"query": "杭州攻略"})

    assert result.success is False
    assert result.error is not None
    assert result.error.layer is ErrorLayer.ROUTING
    assert result.error.code == "capability_unavailable"


async def test_discovery_isolates_server_failures_and_skips_incompatible_tools() -> None:
    train_tool = FakeMCPTool(
        "query_trains",
        _object_schema(
            {
                "origin": {"type": "string"},
                "destination": {"type": "string"},
                "date": {"type": "string"},
            },
            ["origin", "destination", "date"],
        ),
        description="12306 train search",
    )
    bad_poi = FakeMCPTool(
        "maps_text_search",
        _object_schema({"unknown_required": {"type": "string"}}, ["unknown_required"]),
        description="Amap POI search",
    )
    client = FakeMCPClient(
        {"train": [train_tool], "amap": [bad_poi]},
        failures={"trip": ConnectionError("trip command missing")},
    )
    adapter = MCPToolAdapter(client, server_names=["train", "amap", "trip"])

    discovery = await adapter.discover()

    assert "trip" in discovery.failed_servers
    assert "trip command missing" in discovery.failed_servers["trip"]
    assert discovery.bindings[Capability.TRAIN][0].server_name == "train"
    assert discovery.bindings[Capability.POI] == []
    assert any("maps_text_search" in warning for warning in discovery.warnings)
    assert any("未发现可用于 poi" in warning for warning in discovery.warnings)


async def test_direct_execute_validates_canonical_params() -> None:
    adapter = MCPToolAdapter(_build_client(), now=lambda: FIXED_NOW)
    with pytest.raises(ToolFailure) as exc_info:
        await adapter.execute(Capability.TRAIN, {"origin": "上海"})
    assert exc_info.value.error.layer is ErrorLayer.PARAMETER
    assert exc_info.value.error.code == "invalid_parameters"


def test_classify_mcp_errors() -> None:
    invalid = classify_mcp_error(
        McpError(ErrorData(code=-32602, message="invalid params")),
        capability=Capability.POI,
    )
    assert invalid.layer is ErrorLayer.PARAMETER
    assert invalid.code == "mcp_invalid_params"
    assert invalid.retryable is False

    method_missing = classify_mcp_error(McpError(ErrorData(code=-32601, message="no method")))
    assert method_missing.layer is ErrorLayer.ROUTING
    assert method_missing.code == "mcp_method_not_found"

    timeout = classify_mcp_error(TimeoutError("slow"))
    assert timeout.layer is ErrorLayer.EXECUTION
    assert timeout.code == "timeout"
    assert timeout.retryable is True

    redirect_request = httpx.Request("GET", "https://mcp.example/train")
    redirect = classify_mcp_error(
        httpx.HTTPStatusError(
            "redirect",
            request=redirect_request,
            response=httpx.Response(302, request=redirect_request),
        )
    )
    assert redirect.layer is ErrorLayer.EXECUTION
    assert redirect.code == "mcp_http_redirect"
    assert redirect.retryable is False
    assert redirect.details["status_code"] == 302

    server_error_request = httpx.Request("GET", "https://mcp.example/train")
    server_error = classify_mcp_error(
        httpx.HTTPStatusError(
            "server error",
            request=server_error_request,
            response=httpx.Response(503, request=server_error_request),
        )
    )
    assert server_error.layer is ErrorLayer.EXECUTION
    assert server_error.retryable is True

    tool_error = classify_mcp_error(ToolException("参数缺失"))
    assert tool_error.layer is ErrorLayer.PARAMETER
    assert tool_error.code == "mcp_invalid_params"

    result_error = classify_mcp_error(KeyError("missing key"))
    assert result_error.layer is ErrorLayer.RESULT
    assert result_error.code == "mcp_result_error"

    generic = classify_mcp_error(RuntimeError("boom"))
    assert generic.layer is ErrorLayer.EXECUTION
    assert generic.code == "mcp_execution_error"
    assert generic.retryable is True


def test_settings_flag_used_for_server_resolution() -> None:
    client = FakeMCPClient({"train": []})
    # Settings is optional; connections on the client take precedence when present.
    adapter = MCPToolAdapter(client, settings=Settings(train_mcp_url="https://train.example/mcp"))
    assert adapter._resolve_server_names() == ["train"]
