"""Canonical tool schemas and MCP input-schema compatibility helpers.

This module owns the canonical tool specifications, parameter aliases, schema
compatibility checks, canonical-to-MCP parameter mapping and query rendering
used by the MCP adapter.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, Field

from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools.base import RateLimit, SideEffectLevel, ToolError, ToolFailure, ToolSpec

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

PARAM_ALIASES: dict[Capability, dict[str, tuple[str, ...]]] = {
    Capability.TRAIN: {
        "origin": (
            "origin",
            "from",
            "from_city",
            "fromCity",
            "from_station",
            "fromStation",
            "departure",
            "start",
            "departure_station",
            "出发站",
        ),
        "destination": (
            "destination",
            "to",
            "to_city",
            "toCity",
            "to_station",
            "toStation",
            "arrival",
            "end",
            "arrival_station",
            "到达站",
        ),
        "date": (
            "date",
            "dep_date",
            "depart_date",
            "departDate",
            "travel_date",
            "departure_date",
            "出发日期",
        ),
        "seat_type": ("seat_type", "seatType", "seat", "type", "座位类型"),
    },
    Capability.ROUTE: {
        "origin": ("origin", "from", "start", "source", "origin_location"),
        "destination": ("destination", "to", "end", "target", "destination_location"),
        "origin_city": ("origin_city", "city", "from_city"),
        "destination_city": ("destination_city", "cityd", "to_city"),
        "mode": ("mode", "type", "travel_mode", "route_type"),
    },
    Capability.WEATHER: {
        "city": ("city", "location", "address", "city_name", "城市"),
        "start_date": ("start_date", "startDate", "date", "begin_date", "start", "forecast_date"),
        "days": ("days", "day_count", "dayCount", "count", "extend_days", "duration"),
    },
    Capability.POI: {
        "city": ("city", "location", "city_name", "cityName", "region", "城市"),
        "keyword": ("keyword", "keywords", "query", "q", "search", "keyword_text", "关键词"),
        "radius": ("radius", "distance", "around_radius", "radius_meters"),
    },
    Capability.HOTEL: {
        "city": (
            "city",
            "location",
            "destination",
            "dest_name",
            "city_name",
            "cityName",
            "城市",
        ),
        "check_in": ("check_in", "checkIn", "checkin", "check_in_date", "arrival_date", "入住日期"),
        "check_out": (
            "check_out",
            "checkOut",
            "checkout",
            "check_out_date",
            "departure_date",
            "离店日期",
        ),
        "guests": ("guests", "guest_count", "guestCount", "adults", "people", "persons", "人数"),
    },
    Capability.TICKET: {
        "poi_id": (
            "poi_id",
            "poiId",
            "attraction_id",
            "attractionId",
            "product_id",
            "productId",
            "ticket_id",
            "ticketId",
            "scenic_id",
            "scenicId",
            "id",
        ),
        "date": ("date", "visit_date", "visitDate", "travel_date", "use_date"),
        "quantity": ("quantity", "count", "num", "people", "tickets"),
    },
    Capability.WEB: {
        "query": ("query", "q", "search_query", "keyword", "search"),
        "max_results": (
            "max_results",
            "maxResults",
            "limit",
            "top_k",
            "topK",
            "num_results",
            "count",
        ),
    },
    Capability.GEOCODE: {
        "address": ("address", "addr", "address_text", "location_text", "地址"),
        "city": ("city", "city_name", "cityName", "region", "城市"),
    },
    Capability.REVERSE_GEOCODE: {
        "location": ("location", "coords", "coordinate", "lnglat", "lng_lat"),
    },
    Capability.POI_DETAIL: {
        "poi_id": ("poi_id", "poiId", "id", "poiID", "POI ID"),
    },
    Capability.NEARBY: {
        "keyword": ("keyword", "keywords", "query", "q", "keyword_text", "关键词"),
        "location": ("location", "center", "coords", "lnglat", "lng_lat"),
        "radius": ("radius", "distance", "around_radius", "radius_meters"),
        "strategy": ("strategy", "strategy_type", "strategyType"),
    },
    Capability.DISTANCE: {
        "origin": ("origin", "origins", "from", "start", "source"),
        "destination": ("destination", "dest", "to", "end", "target"),
        "mode": ("mode", "type", "travel_mode", "travelMode"),
    },
    Capability.NAV_LINK: {
        "lon": ("lon", "lng", "longitude", "经度"),
        "lat": ("lat", "latitude", "纬度"),
    },
    Capability.TAXI_LINK: {
        "slon": ("slon", "start_lon", "source_lon", "start_lng"),
        "slat": ("slat", "start_lat", "source_lat"),
        "sname": ("sname", "start_name", "source_name"),
        "dlon": ("dlon", "dest_lon", "destination_lon", "dest_lng"),
        "dlat": ("dlat", "dest_lat", "destination_lat"),
        "dname": ("dname", "dest_name", "destination_name"),
    },
    Capability.PERSONAL_MAP: {
        "org_name": ("org_name", "orgName", "organization", "organization_name"),
        "line_list": ("line_list", "lineList", "lines"),
    },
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
                "seat_type": {"type": "string", "description": "可选席别。"},
            },
            "required": ["origin", "destination", "date"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=20.0,
        max_results=500,
        result_items_key="candidates",
        cache_ttl_seconds=180,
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
        description="使用高德 MCP 查询城市天气与预报（只读）。",
        capability=Capability.WEATHER,
        parameters_schema={
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 1},
                "start_date": dict(_DATE_SCHEMA),
                "days": {"type": "integer", "minimum": 1, "maximum": 7},
            },
            "required": ["city", "start_date", "days"],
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
        description="通过飞猪 FlyAI MCP 查询酒店，失败时切换 Trip.com MCP（只读）。",
        capability=Capability.HOTEL,
        parameters_schema={
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 1},
                "check_in": dict(_DATE_SCHEMA),
                "check_out": dict(_DATE_SCHEMA),
                "guests": {"type": "integer", "minimum": 1},
            },
            "required": ["city", "check_in", "check_out", "guests"],
            "additionalProperties": False,
        },
        side_effect=SideEffectLevel.READ,
        timeout_seconds=30.0,
        max_results=20,
        result_items_key="candidates",
        cache_ttl_seconds=600,
        max_retries=1,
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
        max_retries=1,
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

    return {
        spec.name: spec.model_copy(deep=True)
        for spec in _CANONICAL_SPECS.values()
    }


def canonical_spec_for(capability: Capability) -> ToolSpec:
    """Return a fresh copy of the canonical tool spec for ``capability``."""
    return _CANONICAL_SPECS[capability].model_copy(deep=True)


class SchemaCompatibility(BaseModel):
    """Result of checking an MCP input schema against a canonical tool schema."""

    capability: Capability
    compatible: bool = True
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    property_map: dict[str, str] = Field(default_factory=dict)


def _schema_properties(schema: Mapping[str, Any]) -> dict[str, Any]:
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        return {str(key): value for key, value in properties.items()}
    return {}


def _schema_required(schema: Mapping[str, Any]) -> list[str]:
    required = schema.get("required")
    if isinstance(required, list):
        return [str(item) for item in required]
    return []


def _target_property(
    property_names: Sequence[str],
    canonical_key: str,
    aliases: Sequence[str],
) -> str | None:
    if not property_names:
        return canonical_key
    lower_lookup = {name.casefold(): name for name in property_names}
    for alias in (canonical_key, *aliases):
        if alias in property_names:
            return alias
        matched = lower_lookup.get(alias.casefold())
        if matched is not None:
            return matched
    return None


def check_schema_compatibility(
    capability: Capability,
    mcp_schema: Mapping[str, Any],
) -> SchemaCompatibility:
    """Map canonical fields to MCP input properties and report schema conflicts."""

    result = SchemaCompatibility(capability=capability)
    if not isinstance(mcp_schema, Mapping) or not mcp_schema:
        result.warnings.append("MCP tool did not declare an input schema; using canonical names.")
        for key in PARAM_ALIASES[capability]:
            result.property_map[key] = key
        return result

    try:
        Draft202012Validator.check_schema(dict(mcp_schema))
    except SchemaError as exc:
        result.compatible = False
        result.errors.append(f"invalid MCP input JSON Schema: {exc.message}")
        return result

    schema_type = mcp_schema.get("type")
    if schema_type is not None and schema_type != "object":
        result.compatible = False
        result.errors.append(f"MCP input schema must be an object schema, got {schema_type!r}")
        return result

    properties = _schema_properties(mcp_schema)
    property_names = list(properties)
    aliases_map = PARAM_ALIASES[capability]
    for canonical_key, aliases in aliases_map.items():
        target = _target_property(property_names, canonical_key, aliases)
        if target is not None:
            result.property_map[canonical_key] = target

    required_mcp = _schema_required(mcp_schema)
    accepted_targets = set(result.property_map.values())
    if not property_names:
        accepted_targets.update(required_mcp)
    for required_name in required_mcp:
        if required_name not in accepted_targets:
            result.compatible = False
            result.errors.append(
                f"MCP required property {required_name!r} cannot be supplied by "
                f"{capability.value} canonical parameters"
            )

    canonical_spec = _CANONICAL_SPECS[capability]
    canonical_required = _schema_required(canonical_spec.parameters_schema)
    for canonical_key in canonical_required:
        if canonical_key in result.property_map:
            continue
        if capability is Capability.ROUTE and canonical_key == "mode":
            continue
        result.warnings.append(
            f"canonical required property {canonical_key!r} is not accepted by MCP "
            f"schema for {capability.value}"
        )

    return result


def _canonical_default(capability: Capability, key: str) -> Any:
    properties = _schema_properties(_CANONICAL_SPECS[capability].parameters_schema)
    prop = properties.get(key)
    if isinstance(prop, Mapping) and "default" in prop:
        return prop["default"]
    return None


def _route_point(value: Any, prop_schema: Any, *, field_name: str) -> Any:
    if not isinstance(value, Mapping):
        return value
    prop_type = prop_schema.get("type") if isinstance(prop_schema, Mapping) else None
    if prop_type == "object" or (
        isinstance(prop_schema, Mapping) and isinstance(prop_schema.get("properties"), Mapping)
    ):
        return dict(value)
    lng = next(
        (value[key] for key in ("lng", "lon", "longitude", "经度") if value.get(key) is not None),
        None,
    )
    lat = next(
        (value[key] for key in ("lat", "latitude", "纬度") if value.get(key) is not None),
        None,
    )
    if lng is not None and lat is not None:
        return f"{lng},{lat}"
    name = value.get("name") or value.get("address")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if prop_type in (None, "string"):
        try:
            return json.dumps(dict(value), ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(value)
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_param_mapping_failed",
            message=f"无法将路径参数 {field_name} 映射到 MCP 输入 Schema",
            retryable=False,
            details={"field": field_name, "value_type": type(value).__name__},
        )
    )


_DISTANCE_MODE_TO_AMAP: dict[str, str] = {
    "straight": "0",
    "driving": "1",
    "walking": "3",
}

_STRING_SCHEMA_TYPES = frozenset({"string"})


def _prop_schema_type(prop_schema: Any) -> Any:
    if isinstance(prop_schema, Mapping):
        return prop_schema.get("type")
    return None


def _coordinate_to_string(value: Any, prop_schema: Any) -> Any:
    if isinstance(value, str):
        return value
    prop_type = _prop_schema_type(prop_schema)
    if prop_type in {"number", "integer"}:
        return value
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return value


def _stringify_for_string_schema(value: Any, prop_schema: Any) -> Any:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        prop_type = _prop_schema_type(prop_schema)
        if prop_type in _STRING_SCHEMA_TYPES:
            return str(value)
    return value


def _transform_value(
    capability: Capability,
    canonical_key: str,
    value: Any,
    prop_schema: Any,
) -> Any:
    if capability is Capability.ROUTE and canonical_key in {"origin", "destination"}:
        return _route_point(value, prop_schema, field_name=canonical_key)
    if capability is Capability.DISTANCE:
        if canonical_key == "origin":
            return _route_point(value, prop_schema, field_name="origin")
        if canonical_key == "destination":
            return _route_point(value, prop_schema, field_name="destination")
        if canonical_key == "mode":
            return _DISTANCE_MODE_TO_AMAP.get(str(value), value)
    if capability is Capability.NEARBY and canonical_key == "radius":
        return _stringify_for_string_schema(value, prop_schema)
    if capability is Capability.NAV_LINK and canonical_key in {"lon", "lat"}:
        return _coordinate_to_string(value, prop_schema)
    if capability is Capability.TAXI_LINK and canonical_key in {
        "slon",
        "slat",
        "dlon",
        "dlat",
    }:
        return _coordinate_to_string(value, prop_schema)
    return value


def normalize_canonical_params(
    capability: Capability,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve alias input keys (for example camelCase) to canonical names."""

    normalized = dict(params)
    aliases_map = PARAM_ALIASES.get(capability, {})
    for canonical_key, aliases in aliases_map.items():
        if canonical_key in normalized and normalized[canonical_key] is not None:
            continue
        for alias in aliases:
            if alias == canonical_key:
                continue
            if alias in normalized and normalized[alias] is not None:
                normalized[canonical_key] = normalized.pop(alias)
                break
    return normalized


def map_canonical_params(
    capability: Capability,
    params: Mapping[str, Any],
    mcp_schema: Mapping[str, Any],
) -> dict[str, Any]:
    """Translate canonical tool parameters into MCP tool arguments and validate."""

    params = normalize_canonical_params(capability, params)
    compatibility = check_schema_compatibility(capability, mcp_schema)
    if not compatibility.compatible:
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_schema_incompatible",
                message=(
                    f"{capability.value} 的 MCP Schema 与规范参数不兼容: "
                    + "; ".join(compatibility.errors)
                ),
                retryable=False,
                details={"errors": compatibility.errors},
            )
        )

    properties = _schema_properties(mcp_schema)
    aliases_map = PARAM_ALIASES[capability]
    mapped: dict[str, Any] = {}
    for canonical_key in aliases_map:
        if canonical_key in params:
            value = params[canonical_key]
        else:
            default = _canonical_default(capability, canonical_key)
            if default is None:
                continue
            value = default
        if value is None:
            continue
        target = compatibility.property_map.get(canonical_key)
        if target is None:
            if properties:
                continue
            target = canonical_key
        prop_schema = properties.get(target)
        mapped[target] = _transform_value(capability, canonical_key, value, prop_schema)

    _validate_mcp_arguments(mapped, mcp_schema, capability)
    return mapped


def _validate_mcp_arguments(
    arguments: Mapping[str, Any],
    schema: Mapping[str, Any],
    capability: Capability,
) -> None:
    if not schema:
        return
    try:
        validator = Draft202012Validator(dict(schema))
        errors = sorted(
            validator.iter_errors(dict(arguments)),
            key=lambda error: [str(part) for part in error.absolute_path],
        )
    except SchemaError as exc:
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.ROUTING,
                code="mcp_schema_invalid",
                message=f"MCP 输入 Schema 无效: {exc.message}",
                retryable=False,
                details={"capability": capability.value},
            )
        ) from exc
    if not errors:
        return
    rendered = [
        {
            "path": "/".join(str(part) for part in error.absolute_path) or "$",
            "message": error.message,
            "validator": error.validator,
        }
        for error in errors
    ]
    summary = "; ".join(f"{item['path']}: {item['message']}" for item in rendered[:3])
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_parameter_validation_failed",
            message=f"MCP 工具参数校验失败: {summary}",
            retryable=False,
            details={"capability": capability.value, "errors": rendered},
        )
    )


def validate_canonical_params(capability: Capability, params: Mapping[str, Any]) -> None:
    """Validate parameters against the canonical schema (for direct handler calls)."""

    spec = _CANONICAL_SPECS[capability]
    validator = Draft202012Validator(spec.parameters_schema)
    normalized_params = normalize_canonical_params(capability, params)
    errors = sorted(
        validator.iter_errors(normalized_params),
        key=lambda error: [str(part) for part in error.absolute_path],
    )
    if not errors:
        return
    rendered = [
        {
            "path": "/".join(str(part) for part in error.absolute_path) or "$",
            "message": error.message,
            "validator": error.validator,
        }
        for error in errors
    ]
    summary = "; ".join(f"{item['path']}: {item['message']}" for item in rendered[:3])
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="invalid_parameters",
            message=f"工具参数校验失败: {summary}",
            retryable=False,
            details={"errors": rendered},
        )
    )


def build_query(capability: Capability, params: Mapping[str, Any]) -> str:
    """Build a deterministic, human-readable query string for evidence provenance."""

    if capability is Capability.TRAIN:
        return (
            f"{params.get('origin', '')}->{params.get('destination', '')} "
            f"{params.get('date', '')}"
        )
    if capability is Capability.ROUTE:
        return (
            f"{params.get('mode', '')}: "
            f"{json.dumps(params.get('origin'), ensure_ascii=False, sort_keys=True)}->"
            f"{json.dumps(params.get('destination'), ensure_ascii=False, sort_keys=True)}"
        )
    if capability is Capability.WEATHER:
        return f"{params.get('city', '')} {params.get('start_date', '')} {params.get('days', '')}d"
    if capability is Capability.POI:
        return f"{params.get('city', '')} {params.get('keyword', '')}".strip()
    if capability is Capability.HOTEL:
        return (
            f"{params.get('city', '')} {params.get('check_in', '')}~"
            f"{params.get('check_out', '')} {params.get('guests', '')}guests"
        )
    if capability is Capability.TICKET:
        return f"{params.get('poi_id', '')} {params.get('date', '')} x{params.get('quantity', '')}"
    if capability is Capability.GEOCODE:
        return f"{params.get('address', '')} {params.get('city', '')}".strip()
    if capability is Capability.REVERSE_GEOCODE:
        return str(params.get("location", ""))
    if capability is Capability.POI_DETAIL:
        return str(params.get("poi_id", ""))
    if capability is Capability.NEARBY:
        return f"{params.get('keyword', '')} @{params.get('location', '')}"
    if capability is Capability.DISTANCE:
        return (
            f"{params.get('mode', 'straight')}: "
            f"{json.dumps(params.get('origin'), ensure_ascii=False, sort_keys=True)}->"
            f"{json.dumps(params.get('destination'), ensure_ascii=False, sort_keys=True)}"
        )
    if capability is Capability.NAV_LINK:
        return f"navi {params.get('lon', '')},{params.get('lat', '')}"
    if capability is Capability.TAXI_LINK:
        return (
            f"taxi {params.get('slon', '')},{params.get('slat', '')}->"
            f"{params.get('dlon', '')},{params.get('dlat', '')}"
        )
    if capability is Capability.PERSONAL_MAP:
        line_list = params.get("line_list")
        line_count = len(line_list) if isinstance(line_list, (list, tuple)) else 0
        return f"personal_map {params.get('org_name', '')} lines={line_count}"
    return str(params.get("query", ""))

__all__ = [
    "CANONICAL_TOOL_BY_CAPABILITY",
    "CAPABILITY_BY_CANONICAL_TOOL",
    "PARAM_ALIASES",
    "SchemaCompatibility",
    "build_query",
    "canonical_spec_for",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "map_canonical_params",
    "normalize_canonical_params",
    "validate_canonical_params",
]
