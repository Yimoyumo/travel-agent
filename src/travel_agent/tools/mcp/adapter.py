"""MCP tool discovery, schema mapping and gateway-compatible handlers.

The adapter discovers tools exposed by configured MCP servers, maps them to the
project's canonical tool names by capability, translates canonical parameters to
the MCP input schema, invokes the existing MCP tool, and normalizes its output
into :class:`Evidence` and :class:`Candidate` records.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import utc_now
from travel_agent.tools.base import ToolContext, ToolError, ToolFailure, ToolSpec
from travel_agent.tools.mcp.compatibility import check_schema_compatibility
from travel_agent.tools.mcp.discovery import (
    MCPClientProtocol,
    MCPDiscoveryResult,
    MCPToolBinding,
    MCPToolInfo,
    _binding_sort_key,
    _extract_schema_from_tool,
    _infer_capability,
    _infer_route_modes,
    _provider_for_server,
)
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.native import (
    is_generic_hotel_binding,
    is_write_like_tool_name,
)
from travel_agent.tools.mcp.native import register_native_tools as _register_native_tools
from travel_agent.tools.mcp.params import (
    map_canonical_params,
    normalize_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.mcp.queries import annotate_dropped_params, build_query
from travel_agent.tools.mcp.specs import (
    _CANONICAL_SPECS,
    CANONICAL_TOOL_BY_CAPABILITY,
    canonical_tool_specs,
)
from travel_agent.tools.mcp_connections import build_connections
from travel_agent.tools.normalizing import NormalizedMCPResult, normalize_mcp_result

if TYPE_CHECKING:
    from travel_agent.tools.registry import ToolRegistry


async def _invoke_mcp_tool(tool: Any, arguments: Mapping[str, Any]) -> Any:
    """Invoke an MCP tool through its async, sync or callable interface."""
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
    """Detect MCP error envelopes and return their error message."""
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


class MCPToolAdapter:
    """Discover MCP tools and expose them through canonical registered tools."""

    def __init__(
        self,
        client: MCPClientProtocol | Any,
        *,
        settings: Settings | None = None,
        server_names: Sequence[str] | None = None,
        now: Any | None = None,
        native_registry: ToolRegistry | None = None,
        discovery_timeout_seconds: float = 30.0,
        discovery_retry_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.settings = settings
        self._server_names = list(server_names) if server_names is not None else None
        self._now = now if callable(now) else utc_now
        self._native_registry = native_registry
        self.discovery_timeout_seconds = max(0.1, float(discovery_timeout_seconds))
        self.discovery_retry_seconds = max(0.0, float(discovery_retry_seconds))
        self._clock = clock
        self.discovery: MCPDiscoveryResult | None = None
        self._discovery_lock: asyncio.Lock | None = None
        self._discovery_lock_loop: asyncio.AbstractEventLoop | None = None

    def _resolve_server_names(self) -> list[str | None]:
        """Resolve server names from explicit config, client connections or settings."""
        if self._server_names is not None:
            return list(self._server_names)
        connections = getattr(self.client, "connections", None)
        if isinstance(connections, Mapping) and connections:
            return [str(name) for name in connections]
        if self.settings is not None:
            return list(build_connections(self.settings))
        return [None]

    async def _get_tools_for_server(self, server_name: str | None) -> Sequence[Any]:
        """Call ``get_tools`` with a server filter when the client supports it."""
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
        """Discover all servers and build sorted capability bindings."""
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
                tools = await asyncio.wait_for(
                    self._get_tools_for_server(raw_server),
                    timeout=self.discovery_timeout_seconds,
                )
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
                if is_write_like_tool_name(name):
                    warnings.append(
                        f"MCP 工具 {server_name}/{name} 疑似写操作，已忽略且不会暴露给 Agent"
                    )
                    info_list.append(
                        MCPToolInfo(
                            server_name=server_name,
                            name=name,
                            description=description,
                            input_schema=input_schema,
                            capability=None,
                        )
                    )
                    continue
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
                if capability is Capability.HOTEL and not is_generic_hotel_binding(
                    name,
                    compatibility.property_map,
                ):
                    warnings.append(
                        f"MCP 工具 {server_name}/{name} 缺少通用酒店核心参数或为专用品牌/套餐工具，"
                        "已忽略该酒店绑定"
                    )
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
        if self._native_registry is not None:
            self.register_native_tools(self._native_registry)
        return self.discovery

    def register_native_tools(
        self,
        registry: ToolRegistry,
        *,
        replace: bool = False,
    ) -> dict[str, ToolSpec]:
        """Register discovered read-only MCP tools with native names and schemas."""
        if self.discovery is None:
            return {}
        return _register_native_tools(
            registry,
            self.discovery,
            invoke_tool=_invoke_mcp_tool,
            is_result_error=_result_is_error,
            now=self._now,
            replace=replace,
        )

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
        """Create a gateway-compatible async handler bound to a capability."""
        async def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            del context
            return await self.execute(capability, params)

        return handler

    def _ordered_bindings(
        self,
        capability: Capability,
        params: Mapping[str, Any],
    ) -> list[MCPToolBinding]:
        """Order route bindings so mode-matching tools are tried first."""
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
        loop = asyncio.get_running_loop()
        headroom = min(0.25, spec.timeout_seconds * 0.1)
        deadline = loop.time() + max(0.1, spec.timeout_seconds - headroom)
        city_param = resolved_params.get("city")
        if not isinstance(city_param, str):
            city_param = resolved_params.get("destination")
        resolved_city = city_param.strip() if isinstance(city_param, str) else None
        fetched_at = self._now()
        ttl = spec.cache_ttl_seconds if spec.cache_ttl_seconds > 0 else None
        attempts: list[dict[str, Any]] = []
        first_provider: str | None = None
        last_error: ToolError | None = None

        for index, binding in enumerate(bindings):
            if first_provider is None:
                first_provider = binding.provider
            remaining_bindings = max(1, len(bindings) - index)
            remaining_budget = deadline - loop.time()
            binding_timeout = max(0.05, remaining_budget / remaining_bindings)
            dropped: list[str] = []
            try:
                arguments = map_canonical_params(
                    capability,
                    resolved_params,
                    binding.input_schema,
                    dropped=dropped,
                )
                if capability is Capability.ROUTE:
                    dropped = [key for key in dropped if key != "mode"]
                raw = await asyncio.wait_for(
                    _invoke_mcp_tool(binding.tool, arguments),
                    timeout=binding_timeout,
                )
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
                if dropped:
                    warnings.append(
                        f"MCP 工具 {binding.server_name}/{binding.tool_name} 不支持参数 "
                        f"{', '.join(dict.fromkeys(dropped))}，已忽略"
                    )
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
                    query=annotate_dropped_params(query, dropped),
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
                attempt: dict[str, Any] = {
                    "provider": binding.provider,
                    "server": binding.server_name,
                    "tool": binding.tool_name,
                    "layer": error.layer.value,
                    "code": error.code,
                    "message": error.message,
                    "retryable": error.retryable,
                }
                if dropped:
                    attempt["ignored_params"] = list(dict.fromkeys(dropped))
                attempts.append(attempt)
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
