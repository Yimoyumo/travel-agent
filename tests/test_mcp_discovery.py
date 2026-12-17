"""MCP tool discovery, schema mapping and compatibility tests."""

from __future__ import annotations

import asyncio

import pytest
from mcp_test_helpers import (
    FIXED_NOW,
    _build_client,
    _object_schema,
)

from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools import (
    SideEffectLevel,
    ToolFailure,
    ToolRegistry,
)
from travel_agent.tools.mcp_adapter import (
    CANONICAL_TOOL_BY_CAPABILITY,
    MCPToolAdapter,
    canonical_tool_specs,
    check_schema_compatibility,
    map_canonical_params,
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
