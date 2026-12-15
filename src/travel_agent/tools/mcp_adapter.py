"""MCP tool discovery, schema mapping and gateway-compatible handlers.

The adapter discovers tools exposed by configured MCP servers, maps them to the
project's canonical tool names by capability, translates canonical parameters to
the MCP input schema, invokes the existing MCP tool, and normalizes its output
into :class:`Evidence` and :class:`Candidate` records.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol, cast

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from langchain_core.tools import ToolException
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, Field

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import utc_now
from travel_agent.tools.base import (
    RateLimit,
    SideEffectLevel,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolSpec,
)
from travel_agent.tools.mcp_connections import (
    PROVIDER_BY_SERVER,
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
    build_connections,
)
from travel_agent.tools.normalizers import NormalizedMCPResult, normalize_mcp_result
from travel_agent.tools.registry import ToolRegistry

CANONICAL_TOOL_BY_CAPABILITY: dict[Capability, str] = {
    Capability.TRAIN: "search-trains",
    Capability.ROUTE: "search-route",
    Capability.WEATHER: "search-weather",
    Capability.POI: "search-pois",
    Capability.HOTEL: "search-hotels",
    Capability.TICKET: "search-tickets",
    Capability.WEB: "search-web",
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
}


def canonical_tool_specs() -> dict[str, ToolSpec]:
    """Return fresh copies of all canonical read-tool specifications."""

    return {
        spec.name: spec.model_copy(deep=True)
        for spec in _CANONICAL_SPECS.values()
    }


def canonical_spec_for(capability: Capability) -> ToolSpec:
    return _CANONICAL_SPECS[capability].model_copy(deep=True)


class MCPClientProtocol(Protocol):
    async def get_tools(self, *, server_name: str | None = None) -> Sequence[Any]: ...


class SchemaCompatibility(BaseModel):
    """Result of checking an MCP input schema against a canonical tool schema."""

    capability: Capability
    compatible: bool = True
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    property_map: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MCPToolInfo:
    """Discovered MCP tool metadata."""

    server_name: str
    name: str
    description: str
    input_schema: dict[str, Any]
    capability: Capability | None = None


@dataclass(slots=True)
class MCPToolBinding:
    """Binding from a capability to a concrete discovered MCP tool."""

    capability: Capability
    server_name: str
    provider: str
    tool_name: str
    tool: Any
    input_schema: dict[str, Any]
    modes: tuple[str, ...] = ()
    schema_warnings: list[str] = field(default_factory=list)
    order: int = 0


@dataclass(slots=True)
class MCPDiscoveryResult:
    """Outcome of discovering MCP tools and binding canonical capabilities."""

    tools_by_server: dict[str, list[MCPToolInfo]]
    bindings: dict[Capability, list[MCPToolBinding]]
    failed_servers: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _extract_schema_from_tool(tool: Any) -> dict[str, Any]:
    for attr in ("input_schema", "inputSchema"):
        value = getattr(tool, attr, None)
        if isinstance(value, Mapping):
            return cast(dict[str, Any], _jsonable_schema(dict(value)))
    args_schema = getattr(tool, "args_schema", None)
    if isinstance(args_schema, Mapping):
        return cast(dict[str, Any], _jsonable_schema(dict(args_schema)))
    if isinstance(args_schema, type) and issubclass(args_schema, BaseModel):
        return args_schema.model_json_schema(by_alias=True)
    if isinstance(args_schema, BaseModel):
        return type(args_schema).model_json_schema(by_alias=True)
    schema_method = getattr(args_schema, "model_json_schema", None)
    if callable(schema_method):
        result = schema_method(by_alias=True)
        if isinstance(result, Mapping):
            return cast(dict[str, Any], _jsonable_schema(dict(result)))
    for attr in ("parameters", "args"):
        value = getattr(tool, attr, None)
        if isinstance(value, Mapping):
            return cast(dict[str, Any], _jsonable_schema(dict(value)))
    return {"type": "object", "properties": {}}


def _jsonable_schema(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable_schema(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable_schema(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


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


def _transform_value(
    capability: Capability,
    canonical_key: str,
    value: Any,
    prop_schema: Any,
) -> Any:
    if capability is Capability.ROUTE and canonical_key in {"origin", "destination"}:
        return _route_point(value, prop_schema, field_name=canonical_key)
    return value


def map_canonical_params(
    capability: Capability,
    params: Mapping[str, Any],
    mcp_schema: Mapping[str, Any],
) -> dict[str, Any]:
    """Translate canonical tool parameters into MCP tool arguments and validate."""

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
    errors = sorted(
        validator.iter_errors(dict(params)),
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


_ROUTE_MODE_TOKENS: dict[str, tuple[str, ...]] = {
    "driving": ("driving", "drive", "car", "驾车", "navi"),
    "bus": ("transit", "bus", "public", "公交", "地铁"),
    "walk": ("walk", "foot", "步行"),
    "bike": ("bike", "bicycle", "cycle", "cycling", "骑行"),
}

_SERVER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "train": ("train", "12306", "车次", "余票", "时刻", "station"),
    "amap": ("amap", "maps_", "gaode", "高德"),
    "tavily": ("tavily", "search", "web", "crawl", "extract"),
    "fliggy": ("fliggy", "flyai", "hotel", "酒店", "ticket", "门票", "attraction"),
    "trip": ("trip", "ctrip", "china-travel", "hotel", "酒店", "ticket", "门票"),
}


def _infer_capability(server_name: str, tool_name: str, description: str) -> Capability | None:
    text = f"{tool_name} {description}".casefold()
    name = tool_name.casefold()

    if server_name == SERVER_TRIP and name == "search_attractions":
        return Capability.POI
    if any(token in name for token in ("weather", "forecast", "tianqi", "天气")):
        return Capability.WEATHER
    if any(token in name for token in ("train", "12306", "车次", "余票", "train_no")):
        return Capability.TRAIN
    if any(
        token in name
        for token in ("direction", "route", "routing", "navigation", "navi", "路径", "导航")
    ):
        return Capability.ROUTE
    if any(token in name for token in ("hotel", "accommodation", "stay", "酒店", "民宿", "room")):
        return Capability.HOTEL
    if any(
        token in name
        for token in ("ticket", "门票", "attraction", "scenic", "sku", "product")
    ):
        return Capability.TICKET
    if any(
        token in name
        for token in ("poi", "place", "around_search", "text_search", "search_detail", "景点")
    ):
        return Capability.POI
    if server_name == SERVER_TRAIN:
        return Capability.TRAIN
    if server_name == SERVER_AMAP:
        if any(token in text for token in ("poi", "search", "around", "景点")):
            return Capability.POI
        return None
    if server_name == SERVER_TAVILY:
        return Capability.WEB
    if server_name in {SERVER_FLIGGY, SERVER_TRIP}:
        if any(token in text for token in ("hotel", "酒店", "accommodation", "stay")):
            return Capability.HOTEL
        if any(token in text for token in ("ticket", "门票", "attraction", "scenic")):
            return Capability.TICKET
    if any(token in text for token in _SERVER_KEYWORDS.get(server_name, ())):
        if any(token in text for token in ("hotel", "酒店")):
            return Capability.HOTEL
        if any(token in text for token in ("ticket", "门票")):
            return Capability.TICKET
    if any(token in name for token in ("search", "query", "recommend", "guide", "攻略")):
        return None
    return None


def _infer_route_modes(tool_name: str, description: str) -> tuple[str, ...]:
    text = f"{tool_name} {description}".casefold()
    modes = [
        mode
        for mode, tokens in _ROUTE_MODE_TOKENS.items()
        if any(token in text for token in tokens)
    ]
    return tuple(modes)


def _provider_for_server(server_name: str, tool: Any) -> str:
    provider = PROVIDER_BY_SERVER.get(server_name)
    if provider is not None:
        return provider
    metadata = getattr(tool, "metadata", None)
    if isinstance(metadata, Mapping):
        meta_provider = metadata.get("provider")
        if isinstance(meta_provider, str) and meta_provider.strip():
            return meta_provider.strip()
    return server_name or "mcp"


def _server_priority(capability: Capability, server_name: str) -> int:
    if capability in {Capability.HOTEL, Capability.TICKET}:
        if server_name == SERVER_FLIGGY:
            return 0
        if server_name == SERVER_TRIP:
            return 1
        return 2
    if capability in {Capability.ROUTE, Capability.WEATHER, Capability.POI}:
        return 0 if server_name == SERVER_AMAP else 1
    if capability is Capability.TRAIN:
        return 0 if server_name == SERVER_TRAIN else 1
    if capability is Capability.WEB:
        return 0 if server_name == SERVER_TAVILY else 1
    return 0


def _tool_priority(capability: Capability, tool_name: str) -> int:
    name = tool_name.casefold()
    preferred_tokens: dict[Capability, tuple[str, ...]] = {
        Capability.TRAIN: ("search", "query", "train"),
        Capability.ROUTE: ("direction", "route", "路径"),
        Capability.WEATHER: ("weather", "forecast", "天气"),
        Capability.POI: ("poi", "text_search", "search", "景点"),
        Capability.HOTEL: ("hotel", "search", "酒店"),
        Capability.TICKET: ("ticket", "search", "门票"),
        Capability.WEB: ("search", "tavily"),
    }
    tokens = preferred_tokens.get(capability, ())
    matched = sum(1 for token in tokens if token in name)
    return -matched


def _binding_sort_key(
    capability: Capability,
    binding: MCPToolBinding,
) -> tuple[int, int, int]:
    return (
        _server_priority(capability, binding.server_name),
        _tool_priority(capability, binding.tool_name),
        binding.order,
    )


async def _invoke_mcp_tool(tool: Any, arguments: Mapping[str, Any]) -> Any:
    ainvoke = getattr(tool, "ainvoke", None)
    if callable(ainvoke):
        result = ainvoke(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    invoke = getattr(tool, "invoke", None)
    if callable(invoke):
        result = invoke(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    if callable(tool):
        result = tool(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    raise TypeError(f"MCP tool {type(tool).__name__} is not callable")


def _result_is_error(raw: Any) -> tuple[bool, str]:
    if isinstance(raw, Mapping) and raw.get("isError") is True:
        message = raw.get("message") or raw.get("error") or raw.get("content") or "MCP error"
        return True, str(message)
    is_error = getattr(raw, "isError", None)
    if is_error is True:
        return True, str(getattr(raw, "content", "") or "MCP error")
    status = getattr(raw, "status", None)
    if status == "error":
        return True, str(getattr(raw, "content", "") or "MCP tool returned error status")
    return False, ""


def _error_message_from_content(exc: ToolException) -> str:
    message = str(exc)
    return message or type(exc).__name__


def classify_mcp_error(
    exc: BaseException,
    *,
    capability: Capability | None = None,
    server_name: str | None = None,
    tool_name: str | None = None,
) -> ToolError:
    """Classify MCP/transport/tool failures into unified project error layers."""

    if isinstance(exc, ToolFailure):
        return exc.error

    detail: dict[str, Any] = {}
    if capability is not None:
        detail["capability"] = capability.value
    if server_name is not None:
        detail["server"] = server_name
    if tool_name is not None:
        detail["tool"] = tool_name

    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="timeout",
            message="MCP 工具调用超时",
            retryable=True,
            details=detail,
        )

    if isinstance(exc, McpError):
        error = getattr(exc, "error", None)
        code = getattr(error, "code", None)
        message = str(getattr(error, "message", None) or exc)
        mcp_code = code if isinstance(code, int) else -32000
        details = {**detail, "mcp_code": mcp_code}
        if mcp_code == -32602:
            return ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_invalid_params",
                message=f"MCP 参数错误: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code == -32600:
            return ToolError(
                layer=ErrorLayer.PARSING,
                code="mcp_invalid_request",
                message=f"MCP 请求格式错误: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code == -32601:
            return ToolError(
                layer=ErrorLayer.ROUTING,
                code="mcp_method_not_found",
                message=f"MCP 方法不存在: {message}",
                retryable=False,
                details=details,
            )
        if mcp_code in {-32001, -32000}:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_connection_error",
                message=f"MCP 连接错误: {message}",
                retryable=True,
                details=details,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_internal_error",
            message=f"MCP 执行错误: {message}",
            retryable=mcp_code == -32603,
            details=details,
        )

    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        details = {**detail, "status_code": status_code}
        if 300 <= status_code < 400:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_http_redirect",
                message=f"MCP 服务返回重定向 {status_code}，不自动跟随重试",
                retryable=False,
                details=details,
            )
        if status_code in {408, 429} or status_code >= 500:
            return ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_http_server_error",
                message=f"MCP 服务暂时不可用: HTTP {status_code}",
                retryable=True,
                details=details,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_http_client_error",
            message=f"MCP 请求失败: HTTP {status_code}",
            retryable=False,
            details=details,
        )

    if isinstance(exc, httpx.RequestError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_connection_error",
            message=f"MCP 连接失败: {exc}",
            retryable=True,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, ConnectionError | OSError):
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_connection_error",
            message=f"MCP 连接错误: {exc}",
            retryable=True,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, ToolException):
        message = _error_message_from_content(exc)
        lowered = message.casefold()
        parameter_tokens = ("invalid", "validation", "参数", "required", "schema")
        if any(token in lowered for token in parameter_tokens):
            return ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_invalid_params",
                message=f"MCP 工具参数错误: {message}",
                retryable=False,
                details=detail,
            )
        return ToolError(
            layer=ErrorLayer.EXECUTION,
            code="mcp_tool_error",
            message=f"MCP 工具执行失败: {message}",
            retryable=False,
            details=detail,
        )

    if isinstance(exc, ValidationError):
        return ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_parameter_validation_failed",
            message=f"MCP 参数校验失败: {exc.message}",
            retryable=False,
            details={**detail, "path": list(exc.absolute_path)},
        )

    if isinstance(exc, json.JSONDecodeError):
        return ToolError(
            layer=ErrorLayer.RESULT,
            code="mcp_invalid_result",
            message=f"MCP 返回结果无法解析: {exc}",
            retryable=False,
            details=detail,
        )

    if isinstance(exc, ValueError | TypeError):
        return ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_invalid_params",
            message=f"MCP 参数错误: {exc}",
            retryable=False,
            details={**detail, "exception_type": type(exc).__name__},
        )

    if isinstance(exc, KeyError | AttributeError):
        return ToolError(
            layer=ErrorLayer.RESULT,
            code="mcp_result_error",
            message=f"MCP 结果结构异常: {exc}",
            retryable=False,
            details={**detail, "exception_type": type(exc).__name__},
        )

    return ToolError(
        layer=ErrorLayer.EXECUTION,
        code="mcp_execution_error",
        message=str(exc) or type(exc).__name__,
        retryable=True,
        details={**detail, "exception_type": type(exc).__name__},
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
    return str(params.get("query", ""))


class MCPToolAdapter:
    """Discover MCP tools and expose them through canonical registered tools."""

    def __init__(
        self,
        client: MCPClientProtocol | Any,
        *,
        settings: Settings | None = None,
        server_names: Sequence[str] | None = None,
        now: Any | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        self._server_names = list(server_names) if server_names is not None else None
        self._now = now if callable(now) else utc_now
        self.discovery: MCPDiscoveryResult | None = None
        self._discovery_lock: asyncio.Lock | None = None
        self._discovery_lock_loop: asyncio.AbstractEventLoop | None = None

    def _resolve_server_names(self) -> list[str | None]:
        if self._server_names is not None:
            return list(self._server_names)
        connections = getattr(self.client, "connections", None)
        if isinstance(connections, Mapping) and connections:
            return [str(name) for name in connections]
        if self.settings is not None:
            return list(build_connections(self.settings))
        return [None]

    async def _get_tools_for_server(self, server_name: str | None) -> Sequence[Any]:
        get_tools = self.client.get_tools
        signature = inspect.signature(get_tools)
        accepts_server = "server_name" in signature.parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        if accepts_server:
            return cast(Sequence[Any], await get_tools(server_name=server_name))
        return cast(Sequence[Any], await get_tools())

    async def discover(self, *, force: bool = False) -> MCPDiscoveryResult:
        """Discover tools once, sharing a single cold start across parallel calls."""

        if self.discovery is not None and not force:
            return self.discovery
        loop = asyncio.get_running_loop()
        if self._discovery_lock is None or self._discovery_lock_loop is not loop:
            self._discovery_lock = asyncio.Lock()
            self._discovery_lock_loop = loop
        async with self._discovery_lock:
            if self.discovery is not None and not force:
                return self.discovery
            return await self._discover_uncached()

    async def _discover_uncached(self) -> MCPDiscoveryResult:
        tools_by_server: dict[str, list[MCPToolInfo]] = {}
        bindings: dict[Capability, list[MCPToolBinding]] = {
            capability: [] for capability in CANONICAL_TOOL_BY_CAPABILITY
        }
        failed_servers: dict[str, str] = {}
        warnings: list[str] = []
        order = 0

        for raw_server in self._resolve_server_names():
            server_name = raw_server or "default"
            try:
                tools = await self._get_tools_for_server(raw_server)
            except Exception as exc:  # noqa: BLE001 - isolate broken servers at startup
                error = classify_mcp_error(exc, server_name=server_name)
                failed_servers[server_name] = f"{error.code}: {error.message}"
                warnings.append(f"MCP server {server_name} 发现失败: {error.code}: {error.message}")
                continue

            info_list: list[MCPToolInfo] = []
            for tool in tools:
                name = str(getattr(tool, "name", "") or "").strip()
                if not name:
                    continue
                description = str(getattr(tool, "description", "") or "")
                input_schema = _extract_schema_from_tool(tool)
                capability = _infer_capability(server_name, name, description)
                info = MCPToolInfo(
                    server_name=server_name,
                    name=name,
                    description=description,
                    input_schema=input_schema,
                    capability=capability,
                )
                info_list.append(info)
                if capability is None:
                    continue
                compatibility = check_schema_compatibility(capability, input_schema)
                if not compatibility.compatible:
                    message = (
                        f"MCP 工具 {server_name}/{name} 与 {capability.value} 不兼容: "
                        + "; ".join(compatibility.errors)
                    )
                    warnings.append(message)
                    continue
                for warning in compatibility.warnings:
                    warnings.append(f"MCP 工具 {server_name}/{name}: {warning}")
                modes = (
                    _infer_route_modes(name, description)
                    if capability is Capability.ROUTE
                    else ()
                )
                provider = _provider_for_server(server_name, tool)
                order += 1
                bindings[capability].append(
                    MCPToolBinding(
                        capability=capability,
                        server_name=server_name,
                        provider=provider,
                        tool_name=name,
                        tool=tool,
                        input_schema=input_schema,
                        modes=modes,
                        schema_warnings=list(compatibility.warnings),
                        order=order,
                    )
                )
            tools_by_server[server_name] = info_list

        for capability in CANONICAL_TOOL_BY_CAPABILITY:
            if not bindings[capability]:
                warnings.append(f"未发现可用于 {capability.value} 的 MCP 工具")
            bindings[capability].sort(key=partial(_binding_sort_key, capability))

        self.discovery = MCPDiscoveryResult(
            tools_by_server=tools_by_server,
            bindings=bindings,
            failed_servers=failed_servers,
            warnings=warnings,
        )
        return self.discovery

    async def register_tools(
        self,
        registry: ToolRegistry,
        *,
        replace: bool = False,
    ) -> dict[str, ToolSpec]:
        await self.discover()
        specs = canonical_tool_specs()
        for capability, spec in _CANONICAL_SPECS.items():
            handler = self._make_handler(capability)
            registry.register(spec.model_copy(deep=True), handler, replace=replace)
        return specs

    def _make_handler(self, capability: Capability) -> Any:
        async def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            del context
            return await self.execute(capability, params)

        return handler

    def _ordered_bindings(
        self,
        capability: Capability,
        params: Mapping[str, Any],
    ) -> list[MCPToolBinding]:
        assert self.discovery is not None
        candidates = list(self.discovery.bindings.get(capability, []))
        if capability is not Capability.ROUTE:
            return candidates
        mode = str(params.get("mode", ""))
        matching = [binding for binding in candidates if mode in binding.modes]
        generic = [binding for binding in candidates if not binding.modes]
        others = [binding for binding in candidates if binding.modes and mode not in binding.modes]
        return matching + generic + others

    async def execute(
        self,
        capability: Capability,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        validate_canonical_params(capability, params)
        await self.discover()
        bindings = self._ordered_bindings(capability, params)
        if not bindings:
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.ROUTING,
                    code="capability_unavailable",
                    message=f"没有可用的 MCP 数据源支持能力: {capability.value}",
                    retryable=False,
                    details={"capability": capability.value},
                )
            )

        spec = _CANONICAL_SPECS[capability]
        query = build_query(capability, params)
        city_param = params.get("city")
        if not isinstance(city_param, str):
            city_param = params.get("destination")
        resolved_city = city_param.strip() if isinstance(city_param, str) else None
        fetched_at = self._now()
        ttl = spec.cache_ttl_seconds if spec.cache_ttl_seconds > 0 else None
        attempts: list[dict[str, Any]] = []
        first_provider: str | None = None
        last_error: ToolError | None = None

        for binding in bindings:
            if first_provider is None:
                first_provider = binding.provider
            try:
                arguments = map_canonical_params(capability, params, binding.input_schema)
                raw = await _invoke_mcp_tool(binding.tool, arguments)
                is_error, error_message = _result_is_error(raw)
                if is_error:
                    raise ToolFailure(
                        ToolError(
                            layer=ErrorLayer.EXECUTION,
                            code="mcp_tool_error",
                            message=f"MCP 工具返回错误: {error_message}",
                            retryable=False,
                            details={
                                "capability": capability.value,
                                "server": binding.server_name,
                                "tool": binding.tool_name,
                            },
                        )
                    )
                warnings = list(binding.schema_warnings)
                fallback_from = first_provider if first_provider != binding.provider else None
                if fallback_from is not None and attempts:
                    previous = attempts[-1]
                    warnings.append(
                        f"{fallback_from} 调用失败，已切换到 {binding.provider}: "
                        f"{previous.get('message', '')}"
                    )
                normalized: NormalizedMCPResult = normalize_mcp_result(
                    raw,
                    provider=binding.provider,
                    capability=capability,
                    query=query,
                    fetched_at=fetched_at,
                    ttl=ttl,
                    status=EvidenceStatus.LIVE,
                    warnings=warnings,
                    fallback_from=fallback_from,
                    city=resolved_city,
                )
                return normalized.model_dump(mode="json")
            except Exception as exc:  # noqa: BLE001 - classify and fall back by binding order
                error = classify_mcp_error(
                    exc,
                    capability=capability,
                    server_name=binding.server_name,
                    tool_name=binding.tool_name,
                )
                last_error = error
                attempts.append(
                    {
                        "provider": binding.provider,
                        "server": binding.server_name,
                        "tool": binding.tool_name,
                        "layer": error.layer.value,
                        "code": error.code,
                        "message": error.message,
                        "retryable": error.retryable,
                    }
                )
                continue

        if last_error is not None:
            details = dict(last_error.details)
            details["attempts"] = attempts
            raise ToolFailure(
                ToolError(
                    layer=last_error.layer,
                    code=last_error.code,
                    message=last_error.message,
                    retryable=last_error.retryable,
                    details=details,
                )
            )
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.ROUTING,
                code="capability_unavailable",
                message=f"没有可用的 MCP 数据源支持能力: {capability.value}",
                retryable=False,
                details={"capability": capability.value},
            )
        )


# Friendly aliases for callers and tests.
MCPAdapter = MCPToolAdapter

__all__ = [
    "CANONICAL_TOOL_BY_CAPABILITY",
    "CAPABILITY_BY_CANONICAL_TOOL",
    "PARAM_ALIASES",
    "MCPAdapter",
    "MCPClientProtocol",
    "MCPDiscoveryResult",
    "MCPToolAdapter",
    "MCPToolBinding",
    "MCPToolInfo",
    "SchemaCompatibility",
    "build_query",
    "canonical_spec_for",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "classify_mcp_error",
    "map_canonical_params",
    "validate_canonical_params",
]
