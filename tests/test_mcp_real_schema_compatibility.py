"""Regression tests for schemas observed from the configured real MCP servers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from travel_agent.domain.enums import Capability
from travel_agent.tools.mcp_adapter import MCPToolAdapter, map_canonical_params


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
    assert discovery.bindings[Capability.TICKET] == []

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
    assert discovery.bindings[Capability.TICKET] == []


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
