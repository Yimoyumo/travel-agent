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
from jsonschema.exceptions import ValidationError
from langchain_core.tools import ToolException
from mcp.shared.exceptions import McpError
from pydantic import BaseModel

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import utc_now
from travel_agent.tools.base import ToolContext, ToolError, ToolFailure, ToolSpec
from travel_agent.tools.mcp_connections import (
    PROVIDER_BY_SERVER,
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
    build_connections,
)
from travel_agent.tools.mcp_schemas import (
    _CANONICAL_SPECS,
    CANONICAL_TOOL_BY_CAPABILITY,
    CAPABILITY_BY_CANONICAL_TOOL,
    PARAM_ALIASES,
    SchemaCompatibility,
    build_query,
    canonical_spec_for,
    canonical_tool_specs,
    check_schema_compatibility,
    map_canonical_params,
    normalize_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.normalizers import NormalizedMCPResult, normalize_mcp_result
from travel_agent.tools.registry import ToolRegistry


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
    if capability in _AMAP_CAPABILITIES:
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
        """Register all canonical MCP-backed tools on ``registry``."""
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
        """Execute a canonical capability against bound MCP tools with fallback."""
        resolved_params = normalize_canonical_params(capability, params)
        validate_canonical_params(capability, resolved_params)
        await self.discover()
        bindings = self._ordered_bindings(capability, resolved_params)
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
        query = build_query(capability, resolved_params)
        city_param = resolved_params.get("city")
        if not isinstance(city_param, str):
            city_param = resolved_params.get("destination")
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
                arguments = map_canonical_params(
                    capability,
                    resolved_params,
                    binding.input_schema,
                )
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
