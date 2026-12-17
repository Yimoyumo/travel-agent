"""Shared fake MCP client and tool builders for MCP adapter tests."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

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
