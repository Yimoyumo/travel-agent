"""MCP tool metadata, capability inference, provider priorities and bindings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, cast

from pydantic import BaseModel

from travel_agent.domain.enums import Capability
from travel_agent.tools.mcp_connections import (
    PROVIDER_BY_SERVER,
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
)


class MCPClientProtocol(Protocol):
    """Minimal client protocol for listing tools from MCP servers."""

    async def get_tools(self, *, server_name: str | None = None) -> Sequence[Any]:
        """Return discovered tool descriptors, optionally for one server."""
        ...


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
class MCPServerDiscoveryStatus:
    """Per-server discovery status used for retries and diagnostics."""

    server_name: str
    available: bool
    tool_count: int = 0
    last_checked_at: datetime | None = None
    last_error: str | None = None
    next_retry_at: datetime | None = None
    latency_ms: float | None = None


@dataclass(slots=True)
class MCPDiscoveryResult:
    """Outcome of discovering MCP tools and binding canonical capabilities."""

    tools_by_server: dict[str, list[MCPToolInfo]]
    bindings: dict[Capability, list[MCPToolBinding]]
    failed_servers: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    server_status: dict[str, MCPServerDiscoveryStatus] = field(default_factory=dict)


def _extract_schema_from_tool(tool: Any) -> dict[str, Any]:
    """Extract a JSON-compatible input schema from a discovered MCP tool."""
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
    """Recursively convert schema values into JSON-compatible primitives."""
    if isinstance(value, Mapping):
        return {str(key): _jsonable_schema(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable_schema(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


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


_AMAP_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.ROUTE,
        Capability.WEATHER,
        Capability.POI,
        Capability.GEOCODE,
        Capability.REVERSE_GEOCODE,
        Capability.POI_DETAIL,
        Capability.NEARBY,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)


def _infer_capability(server_name: str, tool_name: str, description: str) -> Capability | None:
    """Infer the canonical capability for a discovered MCP tool."""
    text = f"{tool_name} {description}".casefold()
    name = tool_name.casefold()

    if server_name == SERVER_TRIP and name == "search_attractions":
        return Capability.POI
    if any(token in name for token in ("regeocode", "reverse_geocode", "reverse-geocode")):
        return Capability.REVERSE_GEOCODE
    if any(token in name for token in ("personal_map", "personalmap", "personal-map")):
        return Capability.PERSONAL_MAP
    if any(
        token in name
        for token in ("maps_schema_navi", "nav_link", "nav-link", "create_nav")
    ):
        return Capability.NAV_LINK
    if any(token in name for token in ("take_taxi", "take-taxi", "taxi_link", "taxi-link")) or (
        server_name == SERVER_AMAP and "taxi" in name
    ):
        return Capability.TAXI_LINK
    if any(
        token in name
        for token in ("search_detail", "search-detail", "poi_detail", "poi-detail")
    ):
        return Capability.POI_DETAIL
    if any(token in name for token in ("around_search", "around-search", "nearby")):
        return Capability.NEARBY
    if "distance" in name and (server_name == SERVER_AMAP or "maps_distance" in name):
        return Capability.DISTANCE
    if "maps_distance" in name:
        return Capability.DISTANCE
    if any(token in name for token in ("maps_geo", "geocode", "geo_code")) or (
        server_name == SERVER_AMAP and "geo" in name
    ):
        return Capability.GEOCODE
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
    """Infer route transport modes supported by a route tool."""
    text = f"{tool_name} {description}".casefold()
    modes = [
        mode
        for mode, tokens in _ROUTE_MODE_TOKENS.items()
        if any(token in text for token in tokens)
    ]
    return tuple(modes)


def _provider_for_server(server_name: str, tool: Any) -> str:
    """Resolve the provider name for a discovered MCP server/tool pair."""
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
    """Return the lower-is-better priority for a server serving a capability."""
    if capability in {Capability.HOTEL, Capability.TICKET}:
        if server_name == SERVER_FLIGGY:
            return 0
        if server_name == SERVER_TRIP:
            return 1
        return 2
    if capability in _AMAP_CAPABILITIES:
        return 0 if server_name == SERVER_AMAP else 1
    if capability is Capability.TRAIN:
        return 0 if server_name == SERVER_TRAIN else 1
    if capability is Capability.WEB:
        return 0 if server_name == SERVER_TAVILY else 1
    return 0


def _tool_priority(capability: Capability, tool_name: str) -> int:
    """Return the lower-is-better priority for a tool name serving a capability."""
    name = tool_name.casefold()
    preferred_tokens: dict[Capability, tuple[str, ...]] = {
        Capability.TRAIN: ("search", "query", "train"),
        Capability.ROUTE: ("direction", "route", "路径"),
        Capability.WEATHER: ("weather", "forecast", "天气"),
        Capability.POI: ("poi", "text_search", "search", "景点"),
        Capability.HOTEL: ("hotel", "search", "酒店"),
        Capability.TICKET: ("ticket", "search", "门票"),
        Capability.WEB: ("search", "tavily"),
        Capability.GEOCODE: ("maps_geo", "geo"),
        Capability.REVERSE_GEOCODE: ("regeocode",),
        Capability.POI_DETAIL: ("search_detail", "detail"),
        Capability.NEARBY: ("around_search", "nearby"),
        Capability.DISTANCE: ("distance",),
        Capability.NAV_LINK: ("navi",),
        Capability.TAXI_LINK: ("taxi",),
        Capability.PERSONAL_MAP: ("personal_map",),
    }
    tokens = preferred_tokens.get(capability, ())
    matched = sum(1 for token in tokens if token in name)
    return -matched


def _binding_sort_key(
    capability: Capability,
    binding: MCPToolBinding,
) -> tuple[int, int, int]:
    """Return the deterministic ordering key for discovered bindings."""
    return (
        _server_priority(capability, binding.server_name),
        _tool_priority(capability, binding.tool_name),
        binding.order,
    )
