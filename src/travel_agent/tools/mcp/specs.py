"""Canonical tool specifications and capability-to-tool mappings."""

from __future__ import annotations

from typing import Any

from travel_agent.domain.enums import Capability
from travel_agent.tools.base import RateLimit, SideEffectLevel, ToolSpec

CANONICAL_TOOL_BY_CAPABILITY: dict[Capability, str] = {
    Capability.TRAIN: "search-trains",
    Capability.ROUTE: "search-route",
    Capability.WEATHER: "search-weather",
    Capability.POI: "search-pois",
    Capability.HOTEL: "search-hotels",
    Capability.TICKET: "search-tickets",
    Capability.WEB: "search-web",
    Capability.GEOCODE: "geocode-address",
    Capability.REVERSE_GEOCODE: "reverse-geocode",
    Capability.POI_DETAIL: "get-poi-detail",
    Capability.NEARBY: "search-nearby",
    Capability.DISTANCE: "measure-distance",
    Capability.NAV_LINK: "create-nav-link",
    Capability.TAXI_LINK: "create-taxi-link",
    Capability.PERSONAL_MAP: "create-personal-map",
}

CAPABILITY_BY_CANONICAL_TOOL: dict[str, Capability] = {
    name: capability for capability, name in CANONICAL_TOOL_BY_CAPABILITY.items()
}

_DATE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "pattern": r"^\d{4}-\d{2}-\d{2}$",
    "description": "Date in YYYY-MM-DD format.",
}

_CANONICAL_SPECS: dict[Capability, ToolSpec] = {
    Capability.TRAIN: ToolSpec(
        name="search-trains",
        description="查询 12306 城际列车车次、时刻与余票信息（只读）。",
        capability=Capability.TRAIN,
        parameters_schema={
            "type": "object",
            "properties": {
                "origin": {"type": "string", "minLength": 1, "description": "出发站/城市。"},
                "destination": {"type": "string", "minLength": 1, "description": "到达站/城市。"},
                "date": dict(_DATE_SCHEMA),
                "seat_type": {
                    "type": "string",
                    "description": "可选席别；部分数据源支持，不支持时会显式提示已忽略。",
                },
            },
            "required": ["origin", "destination", "date"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=20.0,
        max_results=500,
        result_items_key="candidates",
        cache_ttl_seconds=900,
        max_retries=0,
        rate_limit=RateLimit.per_minute(200),
    ),
    Capability.ROUTE: ToolSpec(
        name="search-route",
        description="使用高德 MCP 查询两点之间的公交、步行、骑行或驾车路径（只读）。",
        capability=Capability.ROUTE,
        parameters_schema={
            "type": "object",
            "properties": {
                "origin": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "lng": {"type": "number"},
                        "lat": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
                "destination": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "lng": {"type": "number"},
                        "lat": {"type": "number"},
                    },
                    "additionalProperties": False,
                },
                "origin_city": {
                    "type": "string",
                    "description": "公共交通规划起点城市；非公交路径可不传。",
                },
                "destination_city": {
                    "type": "string",
                    "description": "公共交通规划终点城市；非公交路径可不传。",
                },
                "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
            },
            "required": ["origin", "destination", "mode"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=10,
        result_items_key="candidates",
        cache_ttl_seconds=600,
        max_retries=1,
    ),
    Capability.WEATHER: ToolSpec(
        name="search-weather",
        description=(
            "使用高德 MCP 查询城市天气与预报（只读）。"
            "高德天气工具只接受城市名称，返回其当前可提供的预报日期；"
            "具体行程日期覆盖情况由确定性天气服务按证据日期核对。"
        ),
        capability=Capability.WEATHER,
        parameters_schema={
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 1},
            },
            "required": ["city"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=7,
        result_items_key="evidence",
        cache_ttl_seconds=1800,
        max_retries=1,
    ),
    Capability.POI: ToolSpec(
        name="search-pois",
        description="使用高德 MCP 查询城市景点与 POI（只读）。",
        capability=Capability.POI,
        parameters_schema={
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 1},
                "keyword": {"type": "string", "minLength": 1},
                "radius": {"type": "integer", "minimum": 1, "maximum": 50000},
            },
            "required": ["city", "keyword"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=20,
        result_items_key="candidates",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.HOTEL: ToolSpec(
        name="search-hotels",
        description=(
            "通过飞猪 FlyAI MCP 查询酒店（失败时切换 Trip.com MCP，只读）。"
            "支持目的地、入住/退房日期，以及可选关键词、附近景点、酒店/民宿/客栈类型、"
            "床型（大床房/双床房/多床房）、星级、排序和每晚最高价筛选；"
            "平台返回的价格可能是最低价房型起价（例如床位房）。"
        ),
        capability=Capability.HOTEL,
        parameters_schema={
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "minLength": 1,
                    "description": "目的地城市，对应飞猪 dest_name。",
                },
                "check_in": dict(_DATE_SCHEMA),
                "check_out": dict(_DATE_SCHEMA),
                "guests": {"type": "integer", "minimum": 1},
                "key_words": {
                    "type": "string",
                    "description": "搜索关键词，可填品牌、酒店名、商圈等。",
                },
                "poi_name": {
                    "type": "string",
                    "description": "附近景点名称，搜索该景点周边酒店。",
                },
                "hotel_types": {
                    "type": "string",
                    "description": "酒店类型：酒店/民宿/客栈。",
                },
                "hotel_bed_types": {
                    "type": "string",
                    "description": "床型筛选：大床房/双床房/多床房，逗号分隔。",
                },
                "hotel_stars": {
                    "type": "string",
                    "description": "星级筛选，逗号分隔 1-5，例如 4,5。",
                },
                "sort": {
                    "type": "string",
                    "enum": ["distance_asc", "rate_desc", "price_asc", "price_desc", "no_rank"],
                    "description": "排序方式：距离/评分/价格升降序或不排序。",
                },
                "max_price": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "每晚最高价格（人民币元）。",
                },
            },
            "required": ["city", "check_in", "check_out"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=30.0,
        max_results=20,
        result_items_key="candidates",
        cache_ttl_seconds=600,
        max_retries=0,
    ),
    Capability.TICKET: ToolSpec(
        name="search-tickets",
        description="通过飞猪 FlyAI MCP 查询景点门票，失败时切换 Trip.com MCP（只读）。",
        capability=Capability.TICKET,
        parameters_schema={
            "type": "object",
            "properties": {
                "poi_id": {"type": "string", "minLength": 1},
                "date": dict(_DATE_SCHEMA),
                "quantity": {"type": "integer", "minimum": 1},
            },
            "required": ["poi_id", "date", "quantity"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=30.0,
        max_results=20,
        result_items_key="candidates",
        cache_ttl_seconds=600,
        max_retries=0,
    ),
    Capability.WEB: ToolSpec(
        name="search-web",
        description="通过 Tavily 官方远程 MCP 查询攻略与网络资料（只读）。",
        capability=Capability.WEB,
        parameters_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=20.0,
        max_results=5,
        result_items_key="candidates",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.GEOCODE: ToolSpec(
        name="geocode-address",
        description="使用高德 MCP 将地址解析为经纬度坐标（只读）。",
        capability=Capability.GEOCODE,
        parameters_schema={
            "type": "object",
            "properties": {
                "address": {"type": "string", "minLength": 1, "description": "待解析的地址。"},
                "city": {"type": "string", "description": "可选城市名。"},
            },
            "required": ["address"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=10,
        result_items_key="evidence",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.REVERSE_GEOCODE: ToolSpec(
        name="reverse-geocode",
        description="使用高德 MCP 将经纬度坐标解析为地址（只读）。",
        capability=Capability.REVERSE_GEOCODE,
        parameters_schema={
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "minLength": 1,
                    "pattern": r"^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$",
                    "description": "经纬度坐标，格式 lng,lat。",
                },
            },
            "required": ["location"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=10,
        result_items_key="evidence",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.POI_DETAIL: ToolSpec(
        name="get-poi-detail",
        description="使用高德 MCP 按 POI ID 查询地点详情（只读）。",
        capability=Capability.POI_DETAIL,
        parameters_schema={
            "type": "object",
            "properties": {"poi_id": {"type": "string", "minLength": 1}},
            "required": ["poi_id"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=10,
        result_items_key="candidates",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.NEARBY: ToolSpec(
        name="search-nearby",
        description="使用高德 MCP 按中心坐标搜索周边 POI（只读）。",
        capability=Capability.NEARBY,
        parameters_schema={
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "minLength": 1},
                "location": {
                    "type": "string",
                    "minLength": 1,
                    "description": "中心点坐标，格式 lng,lat。",
                },
                "radius": {"type": "integer", "minimum": 1, "maximum": 50000},
                "strategy": {"type": "integer", "minimum": 0, "maximum": 10},
            },
            "required": ["keyword", "location"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=20.0,
        max_results=20,
        result_items_key="candidates",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.DISTANCE: ToolSpec(
        name="measure-distance",
        description="使用高德 MCP 测算两点之间的直线、步行或驾车距离（只读）。",
        capability=Capability.DISTANCE,
        parameters_schema={
            "type": "object",
            "properties": {
                "origin": {
                    "description": "起点坐标对象或 lng,lat 字符串。",
                    "anyOf": [
                        {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "lng": {"type": "number"},
                                "lat": {"type": "number"},
                            },
                            "required": ["lng", "lat"],
                            "additionalProperties": False,
                        },
                        {"type": "string", "minLength": 1},
                    ],
                },
                "destination": {
                    "description": "终点坐标对象或 lng,lat 字符串。",
                    "anyOf": [
                        {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "lng": {"type": "number"},
                                "lat": {"type": "number"},
                            },
                            "required": ["lng", "lat"],
                            "additionalProperties": False,
                        },
                        {"type": "string", "minLength": 1},
                    ],
                },
                "mode": {
                    "type": "string",
                    "enum": ["straight", "driving", "walking"],
                    "default": "straight",
                },
            },
            "required": ["origin", "destination"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=20.0,
        max_results=10,
        result_items_key="evidence",
        cache_ttl_seconds=3600,
        max_retries=1,
    ),
    Capability.NAV_LINK: ToolSpec(
        name="create-nav-link",
        description="使用高德 MCP 生成高德地图导航唤端深链（只读）。",
        capability=Capability.NAV_LINK,
        parameters_schema={
            "type": "object",
            "properties": {
                "lon": {"type": ["string", "number"], "description": "终点经度。"},
                "lat": {"type": ["string", "number"], "description": "终点纬度。"},
            },
            "required": ["lon", "lat"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=5,
        result_items_key="evidence",
        cache_ttl_seconds=0,
        max_retries=1,
    ),
    Capability.TAXI_LINK: ToolSpec(
        name="create-taxi-link",
        description="使用高德 MCP 生成高德打车唤端深链（只读，不自动下单）。",
        capability=Capability.TAXI_LINK,
        parameters_schema={
            "type": "object",
            "properties": {
                "slon": {"type": ["string", "number"], "description": "上车点经度。"},
                "slat": {"type": ["string", "number"], "description": "上车点纬度。"},
                "sname": {"type": "string", "description": "上车点名称。"},
                "dlon": {"type": ["string", "number"], "description": "下车点经度。"},
                "dlat": {"type": ["string", "number"], "description": "下车点纬度。"},
                "dname": {"type": "string", "minLength": 1, "description": "下车点名称。"},
            },
            "required": ["dlon", "dlat", "dname"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=5,
        result_items_key="evidence",
        cache_ttl_seconds=0,
        max_retries=1,
    ),
    Capability.PERSONAL_MAP: ToolSpec(
        name="create-personal-map",
        description="使用高德 MCP 生成个性化地图唤端深链（只读）。",
        capability=Capability.PERSONAL_MAP,
        parameters_schema={
            "type": "object",
            "properties": {
                "org_name": {"type": "string", "minLength": 1},
                "line_list": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "minLength": 1},
                            "pointInfoList": {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string", "minLength": 1},
                                        "lon": {"type": "number"},
                                        "lat": {"type": "number"},
                                        "poiId": {"type": "string", "minLength": 1},
                                    },
                                    "required": ["name", "lon", "lat", "poiId"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "required": ["title", "pointInfoList"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["org_name", "line_list"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=15.0,
        max_results=5,
        result_items_key="evidence",
        cache_ttl_seconds=0,
        max_retries=1,
    ),
}


def canonical_tool_specs() -> dict[str, ToolSpec]:
    """Return fresh copies of all canonical read-tool specifications."""

    return {spec.name: spec.model_copy(deep=True) for spec in _CANONICAL_SPECS.values()}


def canonical_spec_for(capability: Capability) -> ToolSpec:
    """Return a fresh copy of the canonical tool spec for ``capability``."""
    return _CANONICAL_SPECS[capability].model_copy(deep=True)
