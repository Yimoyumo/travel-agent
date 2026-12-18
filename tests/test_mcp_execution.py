"""MCP tool execution, fallback, error classification and config tests."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from langchain_core.tools import ToolException
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData
from mcp_test_helpers import (
    FIXED_NOW,
    FakeMCPClient,
    FakeMCPTool,
    _build_client,
    _object_schema,
)

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools import (
    ToolContext,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
)
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS
from travel_agent.tools.mcp_adapter import (
    MCPToolAdapter,
    classify_mcp_error,
    validate_canonical_params,
)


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


async def test_train_evidence_ttl_is_not_tied_to_short_cache_window() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW)
    registry = ToolRegistry()
    await adapter.register_tools(registry)
    gateway = ToolGateway(registry)

    result = await gateway.execute(
        "search-trains",
        {"origin": "上海", "destination": "杭州", "date": "2026-12-20"},
    )

    assert result.success is True
    assert result.data["ttl"] == 900
    assert registry.get("search-trains").spec.cache_ttl_seconds == 900
    assert result.data["evidence"][0]["ttl"] == 900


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


async def test_weather_canonical_schema_accepts_only_real_city_param() -> None:
    validate_canonical_params(Capability.WEATHER, {"city": "杭州"})
    with pytest.raises(ToolFailure) as exc_info:
        validate_canonical_params(
            Capability.WEATHER,
            {"city": "杭州", "start_date": "2026-12-20", "days": 2},
        )
    assert exc_info.value.error.layer is ErrorLayer.PARAMETER
    assert exc_info.value.error.code == "invalid_parameters"

    weather_tool = FakeMCPTool(
        "maps_weather",
        _object_schema({"city": {"type": "string"}}, ["city"]),
        description="天气查询",
        responses=[{"forecasts": [{"date": "2026-12-20", "text": "晴"}]}],
    )
    client = FakeMCPClient({"amap": [weather_tool]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["amap"])
    discovery = await adapter.discover()
    assert not any("maps_weather" in warning for warning in discovery.warnings)
    result = await adapter.execute(Capability.WEATHER, {"city": "杭州"})
    assert weather_tool.calls == [{"city": "杭州"}]
    assert result["query"] == "杭州"
    assert result["warnings"] == []


async def test_ignored_train_seat_type_is_surfaced_in_warning_and_query() -> None:
    train_tool = FakeMCPTool(
        "train.query_train_tickets",
        _object_schema(
            {
                "from_city": {"type": "string"},
                "to_city": {"type": "string"},
                "date": {"type": "string"},
            },
            ["from_city", "to_city", "date"],
        ),
        description="12306 火车票查询",
        responses=[{"trains": [{"train_no": "G7301", "price": 73}]}],
    )
    client = FakeMCPClient({"train": [train_tool]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["train"])
    result = await adapter.execute(
        Capability.TRAIN,
        {
            "origin": "上海",
            "destination": "杭州",
            "date": "2026-12-20",
            "seat_type": "二等座",
        },
    )
    assert train_tool.calls == [
        {"from_city": "上海", "to_city": "杭州", "date": "2026-12-20"}
    ]
    assert any("不支持参数 seat_type" in warning for warning in result["warnings"])
    assert "未传给 MCP 工具: seat_type" in result["query"]


async def test_trip_hotel_fallback_reports_dropped_fliggy_filters() -> None:
    fliggy_hotel = FakeMCPTool(
        "search_hotel",
        _object_schema(
            {
                "dest_name": {"type": "string"},
                "key_words": {"type": "string"},
                "max_price": {"type": "integer"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            ["dest_name"],
        ),
        description="Fliggy hotel search",
        responses=[ToolException("fliggy timeout")],
    )
    trip_hotel = FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city"],
        ),
        description="Trip.com hotel search",
        responses=[{"hotels": [{"hotel_id": "trip-1", "hotel_name": "Trip 酒店", "price": 400}]}],
    )
    client = FakeMCPClient({"fliggy": [fliggy_hotel], "trip": [trip_hotel]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["fliggy", "trip"])
    result = await adapter.execute(
        Capability.HOTEL,
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
            "key_words": "西湖",
            "max_price": 500,
        },
    )
    assert result["provider"] == "trip.com"
    assert result["fallback_from"] == "fliggy"
    assert trip_hotel.calls == [
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
        }
    ]
    warnings: list[str] = result["warnings"]
    assert any(
        "不支持参数 key_words, max_price" in warning for warning in warnings
    )
    assert "未传给 MCP 工具: key_words, max_price" in result["query"]


async def test_slow_primary_binding_times_out_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowMCPTool(FakeMCPTool):
        async def ainvoke(self, arguments: dict[str, Any]) -> Any:
            self.calls.append(dict(arguments))
            await asyncio.sleep(0.3)
            return {"hotels": []}

    fliggy_hotel = SlowMCPTool(
        "search_hotel",
        _object_schema(
            {
                "dest_name": {"type": "string"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            ["dest_name"],
        ),
        description="Fliggy hotel search",
    )
    trip_hotel = FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city"],
        ),
        description="Trip.com hotel search",
        responses=[{"hotels": [{"hotel_id": "trip-1", "hotel_name": "Trip 酒店", "price": 400}]}],
    )
    monkeypatch.setitem(
        _CANONICAL_SPECS,
        Capability.HOTEL,
        _CANONICAL_SPECS[Capability.HOTEL].model_copy(update={"timeout_seconds": 0.5}),
    )
    client = FakeMCPClient({"fliggy": [fliggy_hotel], "trip": [trip_hotel]})
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=["fliggy", "trip"])
    result = await adapter.execute(
        Capability.HOTEL,
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
        },
    )
    assert result["provider"] == "trip.com"
    assert result["fallback_from"] == "fliggy"
    assert any("超时" in warning for warning in result["warnings"])
    assert len(trip_hotel.calls) == 1


async def test_discovery_timeout_isolates_hanging_server() -> None:
    class HangingClient(FakeMCPClient):
        async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
            if server_name == "trip":
                await asyncio.sleep(0.3)
            return await super().get_tools(server_name=server_name)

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
    client = HangingClient({"train": [train_tool], "trip": []})
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "trip"],
        discovery_timeout_seconds=0.05,
    )
    discovery = await adapter.discover()
    assert "trip" in discovery.failed_servers
    assert "timeout" in discovery.failed_servers["trip"]
    assert discovery.bindings[Capability.TRAIN][0].server_name == "train"
